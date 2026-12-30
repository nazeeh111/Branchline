#!/usr/bin/env python3
"""Verify raw, path-restricted study observations against both independent Cargo controls."""

import argparse
import hashlib
import io
import json
import lzma
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "observations.json.xz"
REPO = "nazeeh111/Branchline"
COMMIT = "8edf82cf47edc90295e5a51704008d6143c595ea"
RUN = 52653537609
INPUTS = {
    "automata-11": (
        18202056599,
        "9af2569677e8c8909af07bef111e55611fce54397601d703100618298b8cf3ed",
    ),
    "automata-12": (
        18201357988,
        "6e58b4ed56f8746f3f48fac1b1ea906aadc0ee67b8f5690d131c00940aa931c0",
    ),
    "regex-11": (18201118227, "8260541bd6443826d4453a25ea269952d25e941acb29c23412889b255d6d83c6"),
    "regex-explicit": (
        18200677393,
        "77490a8ee96d29ad84c33f8e55cff6d4ac87557e3002631c46015696a977df68",
    ),
    "regex-8": (18199957791, "1bb7378db04b1a1c7639bccca0d29f20bbcd5d85faedf646276627bbe1d35c93"),
}
MEMBERS = {"commit.txt", "metadata.json", "summary.json", "plan.json", "graph.json"} | {
    f"trial-{i}/{p}" for i in range(3) for p in ("measurements.json", "analysis/report.json")
}


def require(value, why):
    if not value:
        raise ValueError(why)


def api(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/" + path], timeout=120)


def retrieve():
    record = json.loads(api(f"actions/runs/{RUN}"))
    require(
        record["head_sha"] == COMMIT
        and record["head_repository"]["full_name"] == REPO
        and record["conclusion"] == "success"
        and record["path"] == ".github/workflows/broad.yml"
        and record["head_branch"] == "studies/broad-projects",
        "unexpected experiment",
    )
    items = json.loads(api(f"actions/runs/{RUN}/artifacts?per_page=100"))["artifacts"]
    results = {}
    for name, (ident, sha) in INPUTS.items():
        (item,) = [r for r in items if r["id"] == ident]
        require(
            item["name"] == "broad-" + name and item["digest"] == "sha256:" + sha, "different input"
        )
        payload = api(f"actions/artifacts/{ident}/zip")
        require(hashlib.sha256(payload).hexdigest() == sha, "different artifact bytes")
        with zipfile.ZipFile(io.BytesIO(payload)) as src:
            require(sum(f.file_size for f in src.infolist()) < 350_000_000, "oversized input")
            require(all(src.namelist().count(p) == 1 for p in MEMBERS), "missing or duplicate file")
            results[name] = {p: src.read(p).decode("utf-8") for p in sorted(MEMBERS)}
    return results


def verify(data):
    require(data.keys() == INPUTS.keys(), "wrong study inventory")
    total = 0
    for name, files in sorted(data.items()):
        require(
            files.keys() == MEMBERS and files["commit.txt"].strip() == COMMIT,
            "wrong record inventory",
        )
        with tempfile.TemporaryDirectory(prefix="branchline-wide-") as t:
            dest = Path(t)
            for p in MEMBERS:
                path = dest / p
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(files[p].encode("utf-8"))
            # Invoke the independent checker, never any recorded executable.
            subprocess.run([sys.executable, "-B", HERE / "run.py", name, dest], check=True)
            subprocess.run(
                [sys.executable, "-B", HERE / "run.py", "--controls", name, dest], check=True
            )
            d = json.loads(files["summary.json"])
            total += d["trials"] * d["requests"]
            print(
                name,
                d["requests"],
                d["effective"],
                *(round(d["speedup"][k]["median"], 3) for k in ("hack", "grouped")),
                flush=True,
            )
    require(total == 51072, "incomplete coverage")
    print(f"Verified {total:,} checked requests per arm across three rotations and five plans.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pack", action="store_true", help="rebuild from pinned GitHub Actions inputs"
    )
    args = parser.parse_args()
    if args.pack:
        data = retrieve()
        verify(data)
        with lzma.open(DATA, "xt", encoding="utf-8", preset=6) as f:
            json.dump(data, f, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    else:
        require(
            hashlib.sha256(DATA.read_bytes()).hexdigest()
            == "61896753ce6b3c11134410fe7c4ae939f0624d8e8c5c60996cd6d0c97272d690",
            "changed archived data",
        )
        with lzma.open(DATA, "rb") as f:
            raw = f.read(400_000_001)
        require(len(raw) <= 400_000_000, "record too large")
        verify(json.loads(raw))


if __name__ == "__main__":
    main()
