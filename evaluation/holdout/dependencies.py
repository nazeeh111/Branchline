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


def resolve(dest, cache, releases=PAIRS):
    dest.mkdir(parents=True, exist_ok=False)
    summary = {}
    for case in [k for k, v in releases.items() if len(v) >= 2]:
        for row in releases[case]:
            materialize(row, cache)
        with tempfile.TemporaryDirectory(prefix="bl-graph-") as tmp:
            root = Path(tmp).resolve() / "pair"
            manifest(case, root, releases)
            subprocess.run(
                ["cargo", "generate-lockfile", "--quiet"], cwd=root, check=True, timeout=240
            )
            data = (root / "Cargo.lock").read_bytes()
            count = check_lock(case, data.decode(), releases)
            (dest / (case + ".lock")).write_bytes(data)
            summary[case] = hashlib.sha256(data).hexdigest()
            encoded = base64.b64encode(zlib.compress(data, 9)).decode()
            for n in range(0, len(encoded), 1800):
                print("PAIR_LOCK", case, n // 1800, encoded[n : n + 1800], flush=True)
            print("PAIR_HASH", case, count, summary[case], flush=True)
    print("Locked", len(summary), "release comparisons", flush=True)


def vendor(case, root, cache, releases=PAIRS, locks=HERE / "locks"):
    """Use the frozen allowed registry packages for all revisions of the selected library."""
    for row in releases[case]:
        materialize(row, cache)
    path = root / "pair"
    manifest(case, path, releases)
    lock = (locks / (case + ".lock")).read_text()
    count = check_lock(case, lock, releases)
    (path / "Cargo.lock").write_text(lock)
    output = root / "vendor"
    if count:
        subprocess.run(
            ["cargo", "vendor", "--quiet", "--locked", "--versioned-dirs", str(output)],
            cwd=path,
            check=True,
            timeout=300,
        )
    else:
        output.mkdir()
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
        "--dataset", choices=["holdout", "timeline", "inference"], default="holdout"
    )
    args = parser.parse_args()
    folder = EVAL / args.dataset
    releases = json.loads(
        (
            folder / ("versions.json" if args.dataset == "timeline" else "pairs.lock.json")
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
        require(
            {p.name for p in locks.iterdir()} == {c + ".lock" for c in chosen}, "lock inventory"
        )
        counts = [check_lock(c, (locks / (c + ".lock")).read_text(), releases) for c in chosen]
        print(
            "Verified",
            len(counts),
            "dependency graphs,",
            counts.count(0),
            "without registry dependencies",
        )
