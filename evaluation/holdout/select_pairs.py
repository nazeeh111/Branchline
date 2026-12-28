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


def generate(directory=None):
    spec = json.loads((HERE / "spec.json").read_text())
    names = spec["packages"]
    if names != sorted(set(names)) or len(names) != 62:
        raise ValueError("unexpected selection")
    records = {}
    for package in names:
        if directory:
            data = (directory / package).read_bytes()
        else:
            prefix = package[:2] + "/" + package[2:4] if len(package) > 3 else "3/" + package[0]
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
    args = p.parse_args()
    result = generate(args.index)
    text = json.dumps(result, indent=2) + "\n"
    filename = HERE / "pairs.lock.json"
    if args.write:
        with filename.open("x") as dest:
            dest.write(text)
    elif filename.read_text() != text:
        raise ValueError("selected release pairs changed")
    print(len(result), "packages,", sum(len(v) == 2 for v in result.values()), "eligible pairs")
    print("No eligible pair for", ", ".join(k for k, v in result.items() if len(v) != 2))
