#!/usr/bin/env python3
"""Resolve only the dependency graph of the held-out release pairs."""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent
sys.path.insert(0, str(EVAL))
from fetch import materialize  # noqa: E402
from replay import require  # noqa: E402

PAIRS = json.loads((HERE / "pairs.lock.json").read_text())
CASES = [k for k, v in PAIRS.items() if len(v) == 2]
STABLE = "1.94.0"
NIGHTLY = "nightly-2026-09-01"
ROOT = "branchline_holdout_graph"


def identity(row):
    return row["package"] + "-" + row["version"]


def manifest(case, root, releases=PAIRS):
    root.mkdir(parents=True, exist_ok=False)
    text = f'[workspace]\n[package]\nname="{ROOT}"\nversion="0.0.0"\nedition="2021"\n[lib]\npath="lib.rs"\n[dependencies]\n'
    for i, row in enumerate(releases[case]):
        path = EVAL / "corpus" / identity(row)
        text += f"r{i}={{path={json.dumps(str(path))}, package={json.dumps(case)}}}\n"
    (root / "Cargo.toml").write_text(text)
    (root / "lib.rs").write_text("")


def check_lock(case, lock, releases=PAIRS):
    data = tomllib.loads(lock)
    require(data["version"] == 4, "unexpected Cargo.lock format")
    local = set()
    seen = set()
    for entry in data["package"]:
        key = (entry["name"], entry["version"])
        require(key not in seen, "duplicate package")
        seen.add(key)
        if "source" in entry:
            require(
                entry["source"] == "registry+https://github.com/rust-lang/crates.io-index"
                and re.fullmatch("[a-f0-9]{64}", entry["checksum"]),
                "unexpected dependency source",
            )
        else:
            local.add(key)
    require(
        local == {(ROOT, "0.0.0"), *((case, r["version"]) for r in releases[case])},
        "wrong release identities",
    )
    return len(seen) - len(local)


def lockfiles(case, releases, locks):
    """A pair that pins incompatible exact dependencies has two component locks."""
    common = locks / (case + ".lock")
    if common.exists() or len(releases[case]) != 2:
        return [(common, releases)]
    return [(locks / f"{case}-r{i}.lock", {case: [r]}) for i, r in enumerate(releases[case])]


def resolve(dest, cache, releases=PAIRS):
    dest.mkdir(parents=True, exist_ok=False)

    def lock(name, case, selection, split=False):
        with tempfile.TemporaryDirectory(prefix="bl-graph-") as tmp:
            root = Path(tmp).resolve() / "graph"
            manifest(case, root, selection)
            proc = subprocess.run(
                ["cargo", "generate-lockfile", "--quiet"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=240,
            )
            if proc.returncode:
                if (
                    split
                    and "failed to select a version" in proc.stderr
                    and "conflict" in proc.stderr
                ):
                    print("Separate endpoint locks", case, proc.stderr[:600], flush=True)
                    for i, row in enumerate(selection[case]):
                        lock(f"{case}-r{i}", case, {case: [row]})
                    return
                raise ValueError(f"cannot freeze {name}: {proc.stderr[-1400:]}")
            data = (root / "Cargo.lock").read_bytes()
            count = check_lock(case, data.decode(), selection)
            (dest / (name + ".lock")).write_bytes(data)
            encoded = base64.b64encode(zlib.compress(data, 9)).decode()
            for n in range(0, len(encoded), 1800):
                print("PAIR_LOCK", name, n // 1800, encoded[n : n + 1800], flush=True)
            print("PAIR_HASH", name, count, hashlib.sha256(data).hexdigest(), flush=True)

    cases = [case for case, rows in releases.items() if len(rows) >= 2]
    for case in cases:
        for row in releases[case]:
            materialize(row, cache)
        lock(case, case, releases, len(releases[case]) == 2)
    print("Locked", len(cases), "release comparisons", flush=True)


def vendor(case, root, cache, releases=PAIRS, locks=HERE / "locks"):
    """Use only packages from the pinned graph or the union of the two endpoint locks."""
    for row in releases[case]:
        materialize(row, cache)
    output = root / "vendor"
    output.mkdir()
    for i, (filename, selection) in enumerate(lockfiles(case, releases, locks)):
        path = root / f"pair-{i}"
        manifest(case, path, selection)
        lock = filename.read_text()
        count = check_lock(case, lock, selection)
        (path / "Cargo.lock").write_text(lock)
        if count:
            subprocess.run(
                [
                    "cargo",
                    "vendor",
                    "--quiet",
                    "--locked",
                    "--versioned-dirs",
                    "--no-delete",
                    str(output),
                ],
                cwd=path,
                check=True,
                timeout=300,
            )
        require((path / "Cargo.lock").read_text() == lock, "changed lock")
    home = root / "cargo"
    home.mkdir()
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory='
        + json.dumps(str(output))
        + "\n"
    )
    return dict(
        os.environ,
        CARGO_HOME=str(home),
        CARGO_NET_OFFLINE="true",
        CARGO_INCREMENTAL="0",
        CARGO_TERM_COLOR="never",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resolve", type=Path, help="write fresh locks in an empty destination")
    parser.add_argument("--cache", type=Path)
    parser.add_argument(
        "--dataset", choices=["holdout", "timeline", "inference", "intervals"], default="holdout"
    )
    args = parser.parse_args()
    folder = EVAL / args.dataset
    releases = json.loads(
        (
            folder
            / ("versions.json" if args.dataset in ("timeline", "intervals") else "pairs.lock.json")
        ).read_text()
    )
    if args.resolve:
        require(
            subprocess.check_output(["cargo", "-V"], text=True).startswith("cargo " + STABLE + " "),
            "wrong Cargo",
        )
        resolve(args.resolve, args.cache, releases)
    else:
        locks = folder / "locks"
        chosen = [k for k, v in releases.items() if len(v) >= 2]
        expected = set()
        counts = []
        for case in chosen:
            total = 0
            for filename, selection in lockfiles(case, releases, locks):
                expected.add(filename.name)
                total += check_lock(case, filename.read_text(), selection)
            counts.append(total)
        require({p.name for p in locks.iterdir()} == expected, "lock inventory")
        print(
            "Verified",
            len(counts),
            "comparisons using",
            len(expected),
            "locks,",
            counts.count(0),
            "without registry dependencies",
        )
