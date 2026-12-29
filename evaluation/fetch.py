#!/usr/bin/env python3
"""Verify tag archives or published crate bytes before materializing a source tree."""

import argparse
import hashlib
import io
import json
import shutil
import tarfile
import tempfile
import tomllib
from pathlib import Path
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent


def tree(root):
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"unexpected symlink in {root}")
        if path.is_file():
            result[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def materialize(record, cache, *, directory=None):
    name = record["package"] + "-" + record["version"]
    dest = (HERE / "corpus" if directory is None else directory) / name
    archive = cache / (name + ".tgz") if cache else None
    if archive and archive.is_file():
        data = archive.read_bytes()
    else:
        if record.get("source") == "crates.io":
            url = f"https://static.crates.io/crates/{record['package']}/{name}.crate"
        else:
            url = f"https://codeload.github.com/{record['repo']}/tar.gz/refs/tags/{record['tag']}"
        with urlopen(url, timeout=120) as response:
            data = response.read(32 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != record["sha256"]:
        raise ValueError(f"archive drift for {name}")
    if archive and not archive.exists():
        cache.mkdir(parents=True, exist_ok=True)
        with archive.open("xb") as out:
            out.write(data)
    with tempfile.TemporaryDirectory(prefix="branchline-unpack-") as temp:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as src:
            if any(not (m.isfile() or m.isdir()) for m in src.getmembers()):
                raise ValueError(f"non-regular archive member in {name}")
            src.extractall(temp, filter="data")
        (root,) = Path(temp).iterdir()
        meta = tomllib.loads((root / "Cargo.toml").read_text())["package"]
        if (meta["name"], meta["version"]) != (record["package"], record["version"]):
            raise ValueError(f"wrong upstream crate for {name}")
        if not dest.exists():
            shutil.copytree(root, dest)
        if tree(root) != tree(dest):
            raise ValueError(f"local edits or incomplete copy at {dest}, nothing overwritten")
    print("verified", name, record["sha256"][:12], flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("packages", nargs="*")
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    rows = json.loads((HERE / "corpus.lock.json").read_text())
    if set(args.packages) - {r["package"] for r in rows}:
        parser.error("unknown package")
    for record in rows:
        if not args.packages or record["package"] in args.packages:
            materialize(record, args.cache)


if __name__ == "__main__":
    main()
