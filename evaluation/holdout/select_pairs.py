#!/usr/bin/env python3
"""Choose new test pairs from registry metadata, with no source or diagnostic filters."""

import argparse
import json
import re
from pathlib import Path
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent


def versions(rows, spec):
    accepted = {}
    for row in rows:
        v = row["vers"]
        if row["yanked"] or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v):
            continue
        published = row["pubtime"][:10]
        if not spec["from_inclusive"] <= published < spec["until_exclusive"]:
            continue
        key = tuple(map(int, v.split(".")))
        if key in accepted:
            raise ValueError("duplicate registry version")
        accepted[key] = dict(
            package=row["name"],
            version=v,
            source="crates.io",
            sha256=row["cksum"],
            published=row["pubtime"],
        )
    if not accepted:
        return []
    latest = max(accepted)
    width = 1 if latest[0] else (2 if latest[1] else 3)
    earliest = min(k for k in accepted if k[:width] == latest[:width])
    return [accepted[k] for k in sorted({earliest, latest})]


def generate(directory=None, folder=HERE):
    spec = json.loads((folder / "spec.json").read_text())
    names = spec["packages"]
    if names != sorted(set(names)) or len(names) != (62 if folder == HERE else 93):
        raise ValueError("unexpected selection")
    records = {}
    for package in names:
        if directory:
            data = (directory / package).read_bytes()
        else:
            if len(package) < 3:
                prefix = str(len(package))
            elif len(package) == 3:
                prefix = "3/" + package[0]
            else:
                prefix = package[:2] + "/" + package[2:4]
            url = "https://raw.githubusercontent.com/rust-lang/crates.io-index/"
            with urlopen(f"{url}{spec['registry_snapshot']}/{prefix}/{package}", timeout=90) as r:
                data = r.read()
        rows = [json.loads(line) for line in data.splitlines()]
        if not rows or any(r["name"] != package for r in rows):
            raise ValueError(f"wrong index input for {package}")
        records[package] = versions(rows, spec)
    return records


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--index", type=Path, help="flat directory of unmodified registry entries")
    p.add_argument("--write", action="store_true", help="create an absent lock")
    p.add_argument(
        "--inference", action="store_true", help="select the second, disjoint set of packages"
    )
    args = p.parse_args()
    folder = HERE.parent / "inference" if args.inference else HERE
    result = generate(args.index, folder)
    if args.inference and set(result).intersection(
        json.loads((HERE / "pairs.lock.json").read_text())
    ):
        raise ValueError("overlap in the two lists")
    text = json.dumps(result, indent=2) + "\n"
    filename = folder / "pairs.lock.json"
    if args.write:
        with filename.open("x") as dest:
            dest.write(text)
    elif filename.read_text() != text:
        raise ValueError("selected release pairs changed")
    print(len(result), "packages,", sum(len(v) == 2 for v in result.values()), "eligible pairs")
    print("No eligible pair for", ", ".join(k for k, v in result.items() if len(v) != 2))
