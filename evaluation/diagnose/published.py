#!/usr/bin/env python3
"""Withhold intermediate selections and compare a workspace diagnosis to fresh stock Cargo."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from study import DATA, cargo, collect, command, inventory, notice, read, require
from verify_locked import coverage, primary_error, saved_errors, verify

CASES = ("duo-auth", "bombay-grid", "wayland-client", "cairo-lang-casm", "ghapi")
CONFIG = """set -eu
mkdir /tmp/cargo
cp /input/cargo-config /tmp/cargo/config.toml
cd /input/app
"""
ANALYZE = (
    CONFIG
    + """
code=0
/input/branchline diagnose --base-lock /input/before.lock --out /tmp/report --audit "$@" >&2 || code=$?
test "$code" = 1
cd /tmp/report
tar -cf - .
"""
)
STOCK = (
    CONFIG
    + """
exec cargo check --locked --offline --workspace --keep-going --message-format=json "$@"
"""
)


CHECK_PATCH = (
    CONFIG
    + """
cp -R /input/app /tmp/test
cd /tmp/test
git apply --check /input/workspace.patch
git apply /input/workspace.patch
cargo check --workspace --locked --offline --keep-going "$@" >&2
tar -cf - Cargo.toml Cargo.lock
git apply --reverse /input/workspace.patch
cmp Cargo.toml /input/app/Cargo.toml
cmp Cargo.lock /input/app/Cargo.lock
code=0
CARGO_TARGET_DIR=/tmp/withdraw cargo check --workspace --locked --offline --keep-going "$@" >&2 || code=$?
test "$code" = 101
"""
)


def exercise_patch(base, runtime, flags, output, doc, expected, last):
    import tomllib

    patch = doc["patch"]
    require(
        patch["verified"],
        "no verification " + str(patch.get("reason")) + " " + str(patch["attempts"][:1])[:620],
    )
    require(
        patch["scope"] == "updated"
        and patch["applied"]["status"] == "pass"
        and patch["withdrawal"]["errors"] == last["errors"],
        "wrong release or withdrawal",
    )
    mapped = patch["validation"]
    table = {r["mask"]: r for r in mapped["trials"]}
    coverage(mapped, table)
    require(
        not mapped["regressed"] and mapped["fixed"] == [last["mask"]], "wrong repaired selection"
    )
    for row in doc["trials"]:
        m = row["mask"]
        t = table[m]
        if t["status"] == "unknown":
            require(row["status"] == "pass" and t["reason"], "missing reason for a bound")
        else:
            require(
                t["status"] == "pass"
                and t["paired"]
                and t["project"] == f"patched/{m:04x}"
                and inventory((output / t["project"] / "Cargo.lock").read_text())
                == inventory((output / row["project"] / "Cargo.lock").read_text()),
                "selection or evidence drift",
            )
    notice(
        "Manifest replay",
        [
            doc["isolated"]["client"],
            mapped["retained"],
            mapped["fixed"],
            mapped["coverage"]["unresolved"]["count"],
        ],
    )
    (edit,) = patch["edits"]
    require(
        edit["manifest"] == "Cargo.toml"
        and edit["introduced"]
        and edit["package"]["name"] == expected["package"]
        and edit["package"]["version"] == expected["version"]
        and sorted(edit["features"]) == sorted(expected["features"]),
        "different app request",
    )
    shutil.copyfile(output / "workspace.patch", base / "workspace.patch")
    ctrl = subprocess.run(
        [*command(base, runtime), "sh", "-ec", CHECK_PATCH, "forward", *flags],
        capture_output=True,
        timeout=1200,
    )
    require(
        ctrl.returncode == 0,
        "Git and Cargo replay disagreed " + ctrl.stderr.decode(errors="replace")[-650:],
    )
    applied = base / "checked"
    collect(ctrl.stdout, applied)
    require(
        inventory((base / "app/Cargo.lock").read_text())
        == inventory((applied / "Cargo.lock").read_text()),
        "changed registry release",
    )
    original = tomllib.loads((base / "app/Cargo.toml").read_text())
    original["dependencies"][expected["package"]] = {
        "version": "=" + expected["version"],
        "default-features": False,
        "features": edit["features"],
    }
    require(
        tomllib.loads((applied / "Cargo.toml").read_text()) == original,
        "wrong dependency declaration",
    )
    require(
        all(patch["attempts"][i]["status"] == "fail" for i in patch["omissions"])
        and len(patch["omissions"]) == (len(edit["features"]) if len(edit["features"]) > 1 else 0),
        "wrong omission proof",
    )
    notice(
        "Applied patch",
        [
            doc["isolated"]["client"],
            patch["registry_packages"],
            edit["features"],
            len(patch["omissions"]),
        ],
    )


def independent(base, runtime, flags, row, client):
    # This invocation has no access to the report, target directory, cache,
    # or scratch volume used for the diagnosis.
    proc = subprocess.run(
        [*command(base, runtime), "sh", "-ec", STOCK, "control", *flags],
        text=True,
        capture_output=True,
        timeout=1100,
    )
    errors = set()
    finished = []
    built = False
    for line in proc.stdout.splitlines():
        e = json.loads(line)
        if e["reason"] == "build-finished":
            finished.append(e["success"])
        if e["reason"] == "compiler-artifact" and e["manifest_path"] == "/input/app/Cargo.toml":
            built = True
        if e["reason"] == "compiler-message" and e["message"]["level"] == "error":
            require(
                e["manifest_path"] == f"/input/vendor/{client}/Cargo.toml",
                "different failing package",
            )
            msg = e["message"]
            for span in msg["spans"]:
                if span["is_primary"] and (msg.get("code") or {}).get("code"):
                    errors.add(primary_error(e, span))
    passing = row["status"] == "pass"
    require(
        proc.returncode == (0 if passing else 101)
        and finished == [passing]
        and built == passing
        and bool(errors) != passing
        and errors == saved_errors(row),
        "ordinary Cargo disagreed with workspace result " + proc.stderr[-500:],
    )


def compare(entry, binary, blocks, runtime, output, patch):
    cells = entry["projects"][: 4 if entry["kind"] == "interaction" else 2]
    flags = [] if entry["target"] == "host" else ["--target", entry["target"]]
    locks = ["[[package]]".join(blocks[n] for n in cell["lock"]) for cell in cells]
    client = entry["client"] + "-" + entry["version"]
    with tempfile.TemporaryDirectory(prefix="workspace-controls-") as tmp:
        base = Path(tmp).resolve()
        app = base / "app"
        (app / "src").mkdir(parents=True)
        (app / "src/lib.rs").touch()
        require(len({x["manifest"] for x in cells}) == 1, "different client manifests")
        (app / "Cargo.toml").write_text(cells[0]["manifest"])
        (base / "before.lock").write_text(locks[0])
        vendor = base / "vendor"
        vendor.mkdir()
        for lock in (locks[0], locks[-1]):
            (app / "Cargo.lock").write_text(lock)
            cargo(
                app, "vendor", "--quiet", "--versioned-dirs", "--locked", "--no-delete", str(vendor)
            )
            require((app / "Cargo.lock").read_text() == lock, "vendor changed a reference")
        shutil.copy(binary, base / "branchline")
        (base / "cargo-config").write_text(
            '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="/input/vendor"\n'
        )
        # Only the input directory is mounted. No expected outcomes, unused
        # mixed locks, or named case catalog are present in this process.
        extra = ["--patch"] if patch else []
        proc = subprocess.run(
            [*command(base, runtime), "sh", "-ec", ANALYZE, "workspace", *flags, *extra],
            capture_output=True,
            timeout=2600,
        )
        log = proc.stderr.decode(errors="replace")
        require(proc.returncode == 0, "workspace diagnosis failed " + log[-1400:])
        collect(proc.stdout, output)
        doc = read(output / "diagnosis.json")
        require(
            doc["audit"]
            and doc["exit"] == 1
            and doc["workspace"]["offline"]
            and "1.97.0 " in doc["toolchain"]["rustc"],
            "unexpected build settings",
        )
        rows = {r["mask"]: r for r in doc["trials"]}
        coverage(doc, rows)
        require(
            len(rows) == len(cells) == len(doc["trials"])
            and not doc["coverage"]["unresolved"]["count"],
            "partial matrix",
        )
        if len(cells) == 4:
            require(
                doc["coverage"]["names"] == ["serde_with", "url"]
                and doc["coverage"]["minimal_failures"] == [3]
                and set(doc["coverage"]["minimal_rollbacks"]) == {1, 2},
                "wrong joint change",
            )
        (base / "branchline").unlink()
        for cell, lock in zip(cells, locks, strict=True):
            mask = sum(1 << i for i, s in enumerate(cell["name"].split("-")) if s == "after")
            row = rows[mask]
            require(
                row["paired"] and row["status"] == ("fail" if cell["diagnostic"] else "pass"),
                "client outcome differs from historical case",
            )
            require(row["project"] == f"cases/{mask:04x}", "unexpected selection path")
            require(
                inventory((output / row["project"] / "Cargo.lock").read_text()) == inventory(lock),
                "different registry release",
            )
            # The analysis has finished. In the private control app install
            # the reference as the normal lock, independent of any override.
            (app / "Cargo.lock").write_text(lock)
            independent(base, runtime, flags, row, client)
        isolated, count = verify(output / "isolated")
        proof = isolated["investigation"]["repair"]
        require(
            doc["isolated"]["matched"]
            and proof
            and doc["isolated"]["request"] == proof["request"]
            and doc["isolated"]["client"] == entry["client"] + "@" + entry["version"]
            and isolated["toolchain"] == doc["toolchain"]
            and saved_errors(isolated["trials"][1]) == saved_errors(rows[len(cells) - 1]),
            "isolated diagnostic or repair mismatch",
        )
        if patch:
            exercise_patch(
                base, runtime, flags, output, doc, proof["request"], rows[len(cells) - 1]
            )
        notice(
            "Workspace controls",
            [entry["id"], len(cells), doc["coverage"]["names"], count, proof["request"]],
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("case", choices=CASES)
    p.add_argument("output", type=Path)
    p.add_argument("--patch", action="store_true")
    args = p.parse_args()
    binary = args.binary.resolve()
    require(
        json.loads(subprocess.check_output([binary, "reproduce", "--json"])) == [],
        "case catalog present",
    )
    os.environ.update(RUSTUP_TOOLCHAIN="1.97.0", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    runtime = Path(
        subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
    ).resolve()
    data = read(DATA)
    (entry,) = [e for e in data["cases"] if e["id"] == args.case]
    args.output.parent.mkdir(exist_ok=True, parents=True)
    compare(entry, binary, data["blocks"], runtime, args.output, args.patch)


if __name__ == "__main__":
    main()
