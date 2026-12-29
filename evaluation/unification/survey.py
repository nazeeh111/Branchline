#!/usr/bin/env python3
"""Hold the original size and default filters fixed and examine every other feature."""

import argparse
import json
import lzma
import os
import subprocess
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from index_scan import checksum, ordered, selection
from resolve import HERE, candidates, identity, outcome, require, resolve, write

SHARDS = 8


def inventory():
    payload = lzma.decompress((HERE / "hypotheses.json.xz").read_bytes(), memlimit=64 * 1024 * 1024)
    rows = json.loads(payload)
    pin = json.loads((HERE / "selection.json").read_text())
    require(
        len(rows) == pin["candidates"]
        and rows == ordered(rows)
        and checksum(rows) == pin["records_sha256"]
        and selection(rows) == candidates(),
        "registry search differs",
    )
    groups = defaultdict(list)
    for n, r in enumerate(rows):
        if r["kind"] != "union" or not r["defaults"] or r["direct"] > 9:
            continue
        if (r["shared"], r["feature"]) == ("serde", "derive"):
            continue
        key = (identity(r["before"]), identity(r["after"]), identity(r["client"]), r["shared"])
        groups[key].append(n)
    groups = [ids for _, ids in sorted(groups.items())]
    require(len(groups) == 210 and sum(map(len, groups)) == 317, "unexpected survey cohort")
    return rows, groups


def classify(indices, rows, d):
    if "sides" not in d:
        require(d["state"] in ("no-library", "incomplete"), "missing side")
        return d["state"], []
    kinds = {rows[i]["feature"]: outcome(rows[i], d["sides"]) for i in indices}
    lost = sorted(k for k, v in kinds.items() if v == "lost")
    state = (
        "lost"
        if lost
        else (
            "no-loss"
            if set(kinds.values()) <= {"still-enabled", "absent-at-baseline"}
            else next(iter(kinds.values()))
        )
    )
    return state, lost


def inspect(n, ids, rows, output, cache):
    entry = rows[ids[0]]
    try:
        data = resolve(entry, n, output, cache)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        # Keep infrastructure failures visible. No commands or diagnostics from
        # third party code are used as output filenames or workflow directives.
        data = dict(
            index=n, client=identity(entry["client"]), state="incomplete", reason=type(e).__name__
        )
    status, lost = classify(ids, rows, data)
    item = dict(indices=ids, shared=entry["shared"], state=status, lost=lost, observation=data)
    write(output / f"{n:03d}" / "survey.json", item)
    return [n, status, lost]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--shard", type=int, choices=range(SHARDS), required=True)
    args = parser.parse_args()
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    require(
        subprocess.check_output(["cargo", "-V"], text=True).startswith("cargo 1.94.0 "),
        "expected Cargo 1.94.0",
    )
    args.output.mkdir(parents=True)
    rows, groups = inventory()
    table = []
    with tempfile.TemporaryDirectory(prefix="branchline-survey-") as tmp:
        for n, ids in enumerate(groups):
            if n % SHARDS != args.shard:
                continue
            r = rows[ids[0]]
            print("Resolving", n, identity(r["client"]), flush=True)
            row = inspect(n, ids, rows, args.output, Path(tmp))
            table.append(row)
            print("SurveyResult", json.dumps(row, separators=(",", ":")), flush=True)
    write(args.output / "states.json", table)
    print(
        "::notice title=Survey::"
        + json.dumps(
            dict(
                counts=Counter(v[1] for v in table), losses=[v[0] for v in table if v[1] == "lost"]
            ),
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    main()
