#!/usr/bin/env python3
"""Compile both endpoints of every verified loss in the second cohort."""

import argparse
import json
import os
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from build import digest, pair, parse, run
from registry import IMAGE, notice
from resolve import HERE, identity, require, write
from survey import SHARDS, classify, inventory

PIN = json.loads((HERE / "survey-run.json").read_text())


def cases(folder, shard):
    require((folder / "commit.txt").read_text().strip() == PIN["commit"], "resolution commit drift")
    rows, groups = inventory()
    table = []
    selected = []
    for n, ids in enumerate(groups):
        if n % SHARDS != shard:
            continue
        dest = folder / f"{n:03d}"
        r = json.loads((dest / "survey.json").read_text())
        obs = r["observation"]
        row = rows[ids[0]]
        state, lost = classify(ids, rows, obs)
        require(
            (ids, row["shared"], identity(row["client"]), n, state, lost)
            == (r["indices"], r["shared"], obs["client"], obs["index"], r["state"], r["lost"]),
            "survey decision drift",
        )
        table.append([n, state, lost])
        if state != "lost":
            continue
        for side, unit in zip(("before", "after"), obs["sides"], strict=True):
            require(
                unit["state"] == "selected" and unit["sha256"] == digest(dest / (side + ".lock")),
                "resolution lock drift",
            )
        selected.append((n, row, obs, dest, lost))
    require(
        table == json.loads((folder / "states.json").read_text()), "incomplete resolution cohort"
    )
    return selected


def decision(row, d, results):
    a, b = (results[k] for k in ("before", "after"))
    alias = "serde" if row["shared"] == "serde" else "shared"
    for expected, record in zip(d["sides"], (a, b), strict=True):
        artifacts = record["artifacts"]
        if record["verdict"] == "unknown":
            return "unknown"
        if (
            expected["shared"] != artifacts[alias]
            or expected["api"] != artifacts["api"]
            or expected["client"] != artifacts.get("client", expected["client"])
        ):
            return "different-units"
    if a["verdict"] != "pass":
        return "baseline-failed"
    if b["verdict"] == "pass":
        return "retained"
    return "candidate"


def trial(item, dest, cache):
    n, row, d, locks, lost = item
    data = dict(
        index=n,
        client=identity(row["client"]),
        before=identity(row["before"]),
        after=identity(row["after"]),
        shared=row["shared"],
        lost=lost,
    )
    results = {}
    try:
        with tempfile.TemporaryDirectory(prefix="bl-test-") as tmp:
            base = Path(tmp).resolve()
            version = pair(base, row, d, locks, cache)
            for side in ("before", "after"):
                p = run(IMAGE, base, side)
                results[side] = parse(p, row, side, version)
        data["state"] = decision(row, d, results)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        data["state"] = "incomplete"
        data["reason"] = type(exc).__name__
        # Never trust control characters in crate preparation errors.
        detail = str(exc).replace(str(cache), "<cache>").replace(str(base), "<work>")
        print("Preparation", n, json.dumps(detail[-420:], ensure_ascii=True), flush=True)
    record = dest / f"{n:03d}.json"
    write(record, dict(**data, results=results))
    if data["state"] == "candidate":
        notice("Candidate", [data, results["after"]["diagnostics"][:1]])
    print("Observation", json.dumps(data, separators=(",", ":")), flush=True)
    return [n, data["state"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("resolution", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--shard", required=True, type=int, choices=range(SHARDS))
    args = parser.parse_args()
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    require(
        subprocess.check_output(["cargo", "-V"], text=True).startswith("cargo 1.94.0 "),
        "expected Cargo 1.94.0",
    )
    args.output.mkdir(parents=True)
    inputs = cases(args.resolution, args.shard)
    with tempfile.TemporaryDirectory(prefix="bl-survey-") as work:
        table = [trial(it, args.output, Path(work)) for it in inputs]
    write(args.output / "summary.json", dict(image=IMAGE, cases=table))
    notice("Decisions", table)
    print("Trial counts", Counter(k for _, k in table))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notice("Incomplete", str(exc)[:650])
        raise
