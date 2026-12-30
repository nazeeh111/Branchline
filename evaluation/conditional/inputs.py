#!/usr/bin/env python3
"""Locate source edits from immutable registry archives. Never execute a downloaded crate."""

import argparse
import json
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fetch import materialize, tree  # noqa: E402

PINS = json.loads((HERE / "packages.json").read_text())


def source(package, version, root, cache):
    (record,) = [p for p in PINS if p["package"] == package and p["version"] == version]
    materialize(record, cache, directory=root)
    return root / f"{package}-{version}"


def collect(root, cache):
    last = {}
    result = []
    for pin in PINS:
        pkg = pin["package"]
        version = pin["version"]
        folder = source(pkg, version, root, cache)
        files = tree(folder)
        manifest = tomllib.loads((folder / "Cargo.toml").read_text())
        previous = last.get(pkg)
        paths = sorted(p for p in files if p.startswith("src/") and p.endswith(".rs"))
        delta = [p for p in paths if previous and p in previous[1] and files[p] != previous[1][p]]
        summary = dict(
            package=pkg,
            version=version,
            bytes=sum((folder / name).stat().st_size for name in files),
            build="build.rs" in files,
            previous=previous[0] if previous else None,
            common_changes=len(delta),
            features=sorted(manifest.get("features", {})),
        )
        print("::notice title=Package::" + json.dumps(summary, separators=(",", ":")))
        for i in range(0, len(delta), 25):
            print(
                "::notice title=Changed::"
                + json.dumps([pkg, version, delta[i : i + 25]], separators=(",", ":"))
            )
        result.append(dict(meta=summary, files=files, changed=delta))
        last[pkg] = (version, files)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    work = args.directory.resolve()
    work.mkdir(parents=True)
    data = collect(work / "source", work / "cache")
    (work / "files.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
