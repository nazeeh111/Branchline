#!/usr/bin/env python3
"""Cut the downstream wrapper away and exercise the client's own manifest and sources."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

from published import ANALYZE, CHECK_PATCH, STOCK
from study import DATA, cargo, collect, command, inventory, notice, read, require
from verify_locked import coverage, primary_error, saved_errors

# Include all affected catalog clients without optional or dev dependencies
# on the same frozen registry graph. Keep the API migration as a control.
CASES = ("axum_rate_limiter", "duo-auth", "utapi-rs", "pavex_session_memory_store")
DUO = {
    "Cargo.toml": "26c21b94ccbcaeecd60ba41e0fe6ff525f7ed6c6",
    "src/client.rs": "8a0506558d89b53b24891df9999a4d215eae29b3",
}


def project(lock, name, version):
    """Make the client the root. No registry versions may be substituted."""
    header, *blocks = lock.split("[[package]]")
    registry = inventory(lock)
    client = registry.pop((name, version))
    kept = []
    for block in blocks:
        d = tomllib.loads("[[package]]" + block)["package"][0]
        if "source" not in d:
            continue
        if d["name"] == name and d["version"] == version:
            block = "".join(
                line
                for line in block.splitlines(keepends=True)
                if not line.startswith(("source = ", "checksum = "))
            )
        kept.append(block)
    result = "[[package]]".join([header, *kept])
    require(inventory(result) == registry, "client projection changed the registry graph")
    return result, client


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def setup(base, entry, blocks):
    client = entry["client"]
    version = entry["version"]
    probe = base / "probe"
    (probe / "src").mkdir(parents=True)
    (probe / "src/lib.rs").touch()
    vendor = base / "vendor"
    vendor.mkdir()
    hashes = set()
    locks = []
    for cell in entry["projects"][:2]:
        lock = "[[package]]".join(blocks[n] for n in cell["lock"])
        (probe / "Cargo.toml").write_text(cell["manifest"])
        (probe / "Cargo.lock").write_text(lock)
        cargo(
            probe, "vendor", "--quiet", "--versioned-dirs", "--locked", "--no-delete", str(vendor)
        )
        selected, checksum = project(lock, client, version)
        locks.append(selected)
        hashes.add(checksum)
    require(len(hashes) == 1, "client changed")
    shutil.rmtree(probe)
    app = base / "app"
    original = vendor / (client + "-" + version)
    receipt = read(original / ".cargo-checksum.json")
    require(receipt["package"] in hashes, "wrong downstream source")
    for file, digest in receipt["files"].items():
        path = original / file
        require(
            path.resolve().is_relative_to(original)
            and not path.is_symlink()
            and sha(path) == digest,
            "changed source",
        )
    shutil.copytree(original, app)
    (app / ".cargo-checksum.json").unlink()
    mode = "published"
    if (app / "Cargo.toml.orig").is_file():
        data = tomllib.loads((app / "Cargo.toml.orig").read_text())
        if (
            data["package"].get("version") == version
            and ".workspace" not in (app / "Cargo.toml.orig").read_text()
        ):
            shutil.copyfile(app / "Cargo.toml.orig", app / "Cargo.toml")
            mode = "author"
    if client == "duo-auth":
        for file, blob in DUO.items():
            value = subprocess.check_output(
                ["git", "hash-object", "--no-filters", str(app / file)], text=True
            ).strip()
            require(value == blob, "different upstream blob " + file)
    (base / "before.lock").write_text(locks[0])
    (app / "Cargo.lock").write_text(locks[1])
    (base / "cargo-config").write_text(
        '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="/input/vendor"\n'
    )
    notice("Source input", [client, version, mode, sha(app / "Cargo.toml"), next(iter(hashes))])
    return locks


def ordinary(base, runtime, flags, ref):
    result = subprocess.run(
        [*command(base, runtime), "sh", "-ec", STOCK, "stock", *flags],
        capture_output=True,
        text=True,
        timeout=1200,
    )
    passing = ref["status"] == "pass"
    require(
        result.returncode == (0 if passing else 101),
        "stock Cargo disagrees " + result.stderr[-500:],
    )
    errors = set()
    finished = []
    for line in result.stdout.splitlines():
        event = json.loads(line)
        if event["reason"] == "build-finished":
            finished.append(event["success"])
        if event["reason"] == "compiler-message" and event["message"]["level"] == "error":
            require(event["manifest_path"] == "/input/app/Cargo.toml", "error outside client")
            msg = event["message"]
            for span in msg["spans"]:
                if span["is_primary"] and (msg.get("code") or {}).get("code"):
                    errors.add(primary_error(event, span))
    require(errors == saved_errors(ref) and finished == [passing], "client diagnostics disagree")


def compare(base, entry, blocks, runtime, binary, output):
    locks = setup(base, entry, blocks)
    app = base / "app"
    flags = [] if entry["target"] == "host" else ["--target", entry["target"]]
    shutil.copy(binary, base / "branchline")
    proc = subprocess.run(
        [*command(base, runtime), "sh", "-ec", ANALYZE, "analyze", "--patch", *flags],
        capture_output=True,
        timeout=3200,
    )
    require(proc.returncode == 0, "analysis failed " + proc.stderr.decode(errors="replace")[-940:])
    collect(proc.stdout, output)
    doc = read(output / "diagnosis.json")
    rows = {r["mask"]: r for r in doc["trials"]}
    coverage(doc, rows)
    require(
        len(rows) == 2 and not doc["coverage"]["unresolved"]["count"] and doc["isolated"] is None,
        "expected just the two workspace outcomes",
    )
    require(
        rows[0]["status"] == "pass"
        and rows[1]["status"] == "fail"
        and all(
            not error["registry"] and error["package"] == entry["client"]
            for error in rows[1]["errors"]
        ),
        "wrong failure origin",
    )
    (base / "branchline").unlink()
    for i, lock in enumerate(locks):
        (app / "Cargo.lock").write_text(lock)
        ordinary(base, runtime, flags, rows[i])
    proof = doc["patch"]
    if not proof["verified"]:
        notice(
            "Unverified source", [entry["id"], proof["reason"], str(proof["attempts"][:1])[:620]]
        )
        require(
            entry["id"] == "pavex_session_memory_store"
            and not (output / "workspace.patch").exists(),
            "missing intervention",
        )
        return
    validation = proof["validation"]
    coverage(validation, {row["mask"]: row for row in validation["trials"]})
    require(
        validation["retained"] == [0]
        and validation["fixed"] == [1]
        and validation["coverage"]["unresolved"]["count"] == 0,
        "source repair did not pass on both selections",
    )
    (edit,) = proof["edits"]
    require(
        not edit["introduced"]
        and edit["package"]["name"] == "serde"
        and edit["features"] == ["derive"]
        and edit["member"] == entry["client"]
        and edit["manifest"] == "Cargo.toml",
        "unexpected direct edit",
    )
    patch = output / "workspace.patch"
    if entry["id"] == "duo-auth":
        require(
            patch.read_bytes()
            == (DATA.parents[1] / "examples/duo-auth/workspace.patch").read_bytes(),
            "different patch on author sources",
        )
    shutil.copyfile(patch, base / "workspace.patch")
    stock = subprocess.run(
        [*command(base, runtime), "sh", "-ec", CHECK_PATCH, "apply", *flags],
        capture_output=True,
        timeout=1500,
    )
    require(
        stock.returncode == 0,
        "independent Git or Cargo failed " + stock.stderr.decode(errors="replace")[-480:],
    )
    applied = base / "applied"
    collect(stock.stdout, applied)
    require(
        inventory((applied / "Cargo.lock").read_text()) == inventory(locks[-1]), "changed packages"
    )
    expected = tomllib.loads((app / "Cargo.toml").read_text())
    dep = expected["dependencies"]["serde"]
    if isinstance(dep, str):
        dep = {"version": dep}
    dep.setdefault("features", []).append("derive")
    expected["dependencies"]["serde"] = dep
    got = tomllib.loads((applied / "Cargo.toml").read_text())
    require(
        sorted(got["dependencies"]["serde"]["features"]) == sorted(dep["features"]),
        "additional feature",
    )
    got["dependencies"]["serde"]["features"] = dep["features"]
    require(got == expected, "other manifest changes")
    notice(
        "Source patch",
        [
            entry["id"],
            proof["registry_packages"],
            sha(patch),
            sha(applied / "Cargo.toml"),
            (applied / "Cargo.lock").read_bytes() == locks[1].encode(),
            len(rows[1]["errors"]),
        ],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("case", choices=CASES)
    p.add_argument("output", type=Path)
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
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="source-check-") as t:
        compare(Path(t).resolve(), entry, data["blocks"], runtime, binary, args.output)


if __name__ == "__main__":
    main()
