#!/usr/bin/env python3
"""Give a catalog-free CLI just two locks. Compare its diagnoses to external Cargo outcomes."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unification"))
from build import cargo, container, digest  # noqa: E402
from catalog import DATA, read  # noqa: E402
from confirm import collect  # noqa: E402
from export_check import GROUPS  # noqa: E402
from registry import CRATES, IMAGE, notice  # noqa: E402
from resolve import require, write  # noqa: E402

CHECK = """set -eu
mkdir /tmp/cargo
cp /input/cargo-config /tmp/cargo/config.toml
code=0
/input/branchline diagnose /input/old.lock /input/new.lock --audit --out /tmp/results "$@" >&2 || code=$?
case "$code" in 0|1|3) ;; *) exit "$code" ;; esac
cd /tmp/results
printf '%s\\n' "$code" > exit.txt
tar -cf - .
"""


def inventory(lock):
    packages = tomllib.loads(lock)["package"]
    result = {
        (p["name"], p["version"]): p["checksum"] for p in packages if p.get("source") == CRATES
    }
    require(len(result) + 1 == len(packages), "non-registry package in reference")
    return result


def command(base, runtime):
    return [
        *container(base, "."),
        "--mount",
        f"type=bind,src={runtime},dst=/toolchain,readonly",
        "-e",
        "PATH=/toolchain/bin:/usr/local/bin:/usr/bin:/bin",
        IMAGE,
    ]


def check(entry, output, blocks):
    inputs = entry["projects"][: 4 if entry["kind"] == "interaction" else 2]
    doc = read(output / "diagnosis.json")
    reference = 1 if inputs[-1]["diagnostic"] else 0
    require(
        doc["exit"] == int((output / "exit.txt").read_text()) == reference,
        f"different exit for {entry['id']} {str(doc.get('unresolved'))[:390]}",
    )
    require(
        doc["client"]["name"] == entry["client"]
        and doc["client"]["version"] == entry["version"]
        and doc["defaults"]
        and not doc["features"]
        and doc["audit"]
        and doc["target"] == (None if entry["target"] == "host" else entry["target"])
        and f"rustc {entry['compiler']} " in doc["toolchain"]["rustc"],
        "unexpected inputs",
    )
    full = (1 << len(doc["groups"])) - 1
    if len(inputs) == 4:
        require(
            doc["coverage"]["names"] == ["serde_with", "url"], "did not isolate the two branches"
        )
    table = {row["mask"]: row for row in doc["trials"]}
    require(len(table) == len(doc["trials"]) == full + 1, "incomplete comparison")
    for item in inputs:
        if len(inputs) == 4:
            mask = sum(1 << i for i, n in enumerate(item["name"].split("-")) if n == "after")
        else:
            mask = 0 if item["name"] == "before" else full
        row = table[mask]
        diagnostic = item["diagnostic"]
        require(
            row["paired"] and row["status"] == ("fail" if diagnostic else "pass"),
            "mismatched clean replay",
        )
        if diagnostic:
            require(
                any(
                    (d["code"], Path(d["file"]).name, d["line"], d["column"])
                    == (
                        diagnostic["code"],
                        diagnostic["file"],
                        diagnostic["line"],
                        diagnostic["column"],
                    )
                    for d in row["errors"]
                ),
                "wrong failing compiler diagnostic",
            )
        case = output / "cases" / f"{mask:04x}"
        manifest = tomllib.loads((case / "Cargo.toml").read_text())
        require(
            manifest["dependencies"]
            == {
                "client": {
                    "package": entry["client"],
                    "version": "=" + entry["version"],
                    "features": [],
                    "default-features": True,
                }
            }
            and set(manifest) == {"package", "dependencies", "workspace"}
            and (case / "src/lib.rs").read_bytes() == b"",
            "changed wrapper",
        )
        expected = inventory("[[package]]".join(blocks[n] for n in item["lock"]))
        require(
            inventory((case / "Cargo.lock").read_text()) == expected, "changed lock coordinates"
        )
    if len(inputs) == 4:
        require(
            doc["coverage"]["minimal_failures"] == [3]
            and set(doc["coverage"]["minimal_rollbacks"]) == {1, 2},
            "wrong interaction",
        )
    investigation = doc.get("investigation") or {}
    proof = investigation.get("repair")
    want = next((p for p in entry["projects"] if p["name"] == "restored"), None)
    if proof or want:
        notice(
            "Intervention",
            [
                entry["id"],
                proof and proof["request"],
                len(investigation.get("attempts", [])),
                investigation.get("note"),
                [
                    (a["request"]["package"], a["request"]["features"], a["status"])
                    for a in investigation.get("attempts", [])
                ][:10],
            ],
        )
    if want:
        expectations = tomllib.loads(want["manifest"])["dependencies"]
        (extra,) = set(expectations) - {entry["client"]}
        spec = expectations[extra]
        require(
            proof
            and proof["request"]
            == dict(package=extra, version=spec["version"][1:], features=spec["features"]),
            f"did not recover the reference feature intervention on {entry['id']}",
        )
        require(
            inventory((output / "repair/updated/Cargo.lock").read_text())
            == inventory("[[package]]".join(blocks[n] for n in want["lock"])),
            "different repair lock",
        )
        require(
            bool(proof["baseline"]) == (entry["id"] not in {"cairo-lang-casm", "ghapi"}),
            "wrong repair scope",
        )
        require(
            len(proof["omissions"]) == (len(spec["features"]) if len(spec["features"]) > 1 else 0),
            "missing omissions",
        )
    if entry["id"] == "bombay-grid":
        require(
            proof
            and proof["request"]["package"] == "serde"
            and proof["request"]["features"] == ["derive"],
            "lost interaction repair",
        )
    if proof:
        data = doc["providers"]
        notice(
            "Requesters",
            [entry["id"], [[r["mask"], r["feature"], r["active"], r["requesters"]] for r in data]],
        )
        require(
            len(data) == len(doc["trials"]) * len(proof["request"]["features"]),
            "incomplete provider table",
        )
        if entry["id"] == "bombay-grid":
            require(
                {r["mask"]: r["requesters"] for r in data}
                == {
                    0: ["serde_with v3.6.0", "url v2.5.7"],
                    1: ["url v2.5.7"],
                    2: ["serde_with v3.6.0"],
                    3: [],
                }
                and all(r["active"] == (r["mask"] != 3) for r in data),
                "incorrect attribution across the two switches",
            )
    return [
        entry["id"],
        doc["coverage"]["names"],
        doc["coverage"]["minimal_failures"],
        doc["coverage"]["minimal_rollbacks"],
        doc["coverage"]["unresolved"]["count"],
    ]


def run(entry, binary, blocks, runtime, output):
    with tempfile.TemporaryDirectory(prefix="locked-pair-") as t:
        base = Path(t).resolve()
        vendor = base / "vendor"
        vendor.mkdir()
        old = entry["projects"][0]
        new = entry["projects"][3 if entry["kind"] == "interaction" else 1]
        for label, item in (("old", old), ("new", new)):
            folder = base / label
            (folder / "src").mkdir(parents=True)
            (folder / "src/lib.rs").touch()
            (folder / "Cargo.toml").write_text(item["manifest"])
            (folder / "Cargo.lock").write_text("[[package]]".join(blocks[i] for i in item["lock"]))
            cargo(
                folder,
                "vendor",
                "--quiet",
                "--locked",
                "--versioned-dirs",
                "--no-delete",
                str(vendor),
            )
            shutil.copyfile(folder / "Cargo.lock", base / (label + ".lock"))
            shutil.rmtree(folder)
        shutil.copy(binary, base / "branchline")
        (base / "cargo-config").write_text(
            '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="/input/vendor"\n'
        )
        args = [] if entry["target"] == "host" else ["--target", entry["target"]]
        proc = subprocess.run(
            [*command(base, runtime), "sh", "-ec", CHECK, "study", *args],
            capture_output=True,
            timeout=2600,
        )
        log = proc.stderr.decode(errors="replace")
        notice("Diagnosis", [entry["id"], log[-1200:]])
        require(proc.returncode == 0, "diagnosis failed: " + log[-620:])
        collect(proc.stdout, output)
        result = check(entry, output, blocks)
        notice("Verified", result)
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--toolchain", choices=GROUPS, required=True)
    p.add_argument("--shard", type=int, default=0)
    args = p.parse_args()
    binary = args.binary.resolve()
    require(
        json.loads(subprocess.check_output([binary, "reproduce", "--json"])) == [],
        "expected a catalog-free CLI",
    )
    require(args.shard in range(GROUPS[args.toolchain]), "invalid shard")
    os.environ.update(
        RUSTUP_TOOLCHAIN=args.toolchain,
        CARGO_TERM_COLOR="never",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
    )
    runtime = Path(
        subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
    ).resolve()
    data = read(DATA)
    rows = [r for r in data["cases"] if r["compiler"] == args.toolchain][
        args.shard :: GROUPS[args.toolchain]
    ]
    args.output.mkdir(parents=True)
    result = [run(row, binary, data["blocks"], runtime, args.output / row["id"]) for row in rows]
    write(args.output / "study.json", dict(binary=digest(binary), image=IMAGE, results=result))


if __name__ == "__main__":
    main()
