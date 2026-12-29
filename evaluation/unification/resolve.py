#!/usr/bin/env python3
"""Resolve unmodified clients without running their code. Record both selected dependency edges."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fetch import materialize
from replay import require

HERE = Path(__file__).resolve().parent
HOST = "x86_64-unknown-linux-gnu"
FIELDS = ("client", "before", "after")


def candidates():
    return json.loads((HERE / "selection.json").read_text())["selected"]


def identity(row):
    return row["package"] + "-" + row["version"]


def inputs(entry, root, cache):
    for key in FIELDS:
        r = entry[key]
        require(
            r["source"] == "crates.io"
            and re.fullmatch(r"[A-Za-z0-9_-]+", r["package"])
            and re.fullmatch(r"\d+\.\d+\.\d+", r["version"])
            and re.fullmatch("[a-f0-9]{64}", r["sha256"]),
            "unexpected source",
        )
        materialize(r, cache, directory=root)
    return {k: root / identity(entry[k]) for k in FIELDS}


def write(p, data):
    with p.open("x") as f:
        print(json.dumps(data, indent=2, sort_keys=True), file=f)


def manifest(entry, side, paths, dest):
    dest.mkdir()
    (dest / "src").mkdir()
    (dest / "src/lib.rs").write_text("")
    # The additional direct edge pins the release, with all its features off.
    # The normal-only tree below independently requires the edge through the client.
    api = entry[side]["package"]
    v = entry[side]["version"]
    client = entry["client"]["package"]
    text = f'''[workspace]
[package]
name="branchline_resolve"
version="0.0.0"
edition="2021"
publish=false
[dependencies]
client={{package="{client}",path={json.dumps(str(paths["client"]))}}}
pin={{package="{api}",version="={v}",default-features=false}}
[patch.crates-io]
"{api}"={{path={json.dumps(str(paths[side]))}}}
'''
    (dest / "Cargo.toml").write_text(text)


def graph(entry, side, paths, dest):
    manifest(entry, side, paths, dest)
    p = subprocess.run(
        [
            "cargo",
            "tree",
            "--target",
            HOST,
            "--prefix",
            "depth",
            "--edges",
            "normal",
            "--no-dedupe",
            "--depth",
            "2",
            "--format",
            "{p}|{f}",
        ],
        capture_output=True,
        text=True,
        timeout=150,
        cwd=dest,
    )
    if p.returncode:
        return dict(
            state="resolution-error",
            error=next(
                (s[:180] for s in p.stderr.splitlines() if s.startswith("error:")),
                "could not resolve",
            ).replace(str(dest.parent), "<work>"),
        ), None
    lock = (dest / "Cargo.lock").read_bytes()
    document = tomllib.loads(lock.decode())
    wanted = {
        ("branchline_resolve", "0.0.0"),
        (entry["client"]["package"], entry["client"]["version"]),
        (entry[side]["package"], entry[side]["version"]),
    }
    actual = {(p["name"], p["version"]) for p in document["package"] if "source" not in p}
    require(
        wanted == actual and not document.get("patch", {}).get("unused"),
        "unexpected or ignored package",
    )
    require(
        all(
            p["source"] == "registry+https://github.com/rust-lang/crates.io-index"
            and re.fullmatch("[a-f0-9]{64}", p["checksum"])
            for p in document["package"]
            if "source" in p
        ),
        "non-registry transitive dependency",
    )

    def line(role):
        pkg = entry[role]
        return f"{pkg['package']} v{pkg['version']} ({paths[role]})"

    found = {}
    client = False
    for raw in p.stdout.splitlines():
        name, _, labels = raw.rpartition("|")
        enabled = sorted(filter(None, labels.split(",")))
        if name.startswith("1"):
            client = name[1:] == line("client")
            if client:
                found["client"] = enabled
        if client and name.startswith("2"):
            if name[1:] == line(side):
                found["api"] = enabled
            if name.startswith("2" + entry["shared"] + " v"):
                require("shared" not in found, "ambiguous shared dependency")
                found["shared"] = enabled
                found["version"] = name.split(" v", 1)[1]
    if len(found) != 4:
        return dict(state="inactive-or-unsupported", observed=sorted(found)), None
    return dict(
        state="selected",
        sha256=hashlib.sha256(lock).hexdigest(),
        registry=len(document["package"]) - 3,
        **found,
    ), lock


def outcome(row, records):
    before, after = records
    if any(v["state"] != "selected" for v in records):
        return "unresolved"
    if before["client"] != after["client"] or before["version"] != after["version"]:
        return "different-inputs"
    f = row["feature"]
    if f not in before["shared"]:
        return "absent-at-baseline"
    if f in after["shared"]:
        return "still-enabled"
    return "lost"


def has_library(path):
    pkg = tomllib.loads((path / "Cargo.toml").read_text())
    if "lib" in pkg:
        return True
    return (path / "src/lib.rs").is_file() and pkg["package"].get("autolib", True)


def resolve(row, n, root, cache):
    dest = root / f"{n:03d}"
    dest.mkdir()
    with tempfile.TemporaryDirectory(prefix="bl-resolve-") as tmp:
        work = Path(tmp).resolve()
        paths = inputs(row, work / "input", cache)
        if not has_library(paths["client"]):
            return dict(index=n, client=identity(row["client"]), state="no-library")
        sides = []
        for side in ("before", "after"):
            details, data = graph(row, side, paths, work / side)
            if data is not None:
                (dest / (side + ".lock")).write_bytes(data)
            sides.append(details)
        return dict(index=n, client=identity(row["client"]), state=outcome(row, sides), sides=sides)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--shard", type=int, choices=range(4))
    args = p.parse_args()
    require(
        subprocess.check_output(["cargo", "-V"], text=True).startswith("cargo 1.94.0 "),
        "expected Cargo 1.94.0",
    )
    os.environ.update(
        CARGO_TERM_COLOR="never",
        CARGO_INCREMENTAL="0",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
    )
    args.output.mkdir(parents=True)
    results = []
    with tempfile.TemporaryDirectory(prefix="bl-input-") as tmp:
        for i, row in enumerate(candidates()):
            if args.shard is not None and i % 4 != args.shard:
                continue
            result = resolve(row, i, args.output, Path(tmp))
            write(args.output / f"{i:03d}" / "resolution.json", result)
            results.append([i, result["state"]])
    write(args.output / "states.json", results)
    print("::notice title=Resolution::" + json.dumps(results, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(
            "::error title=Resolution::"
            + str(e).replace("%", "%25").replace("\r", " ").replace("\n", " ")[:750]
        )
        raise
