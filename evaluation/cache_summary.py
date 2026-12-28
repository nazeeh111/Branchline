#!/usr/bin/env python3
"""Check the published provider counts, optionally against a fresh directory of runs."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from replay import require

HERE = Path(__file__).resolve().parent / "results/cache"
CASES = {
    "pulse": (120, 3),
    "series": (544, 246),
    "arrayvec": (512, 64),
    "bytes": (256, 64),
    "once_cell-clean": (128, 32),
}
HASHES = {"report", "providers", "graph_loads"}


def measured(row):
    return {k: v for k, v in row.items() if k not in HASHES}


def check(summary):
    require(summary.keys() == CASES.keys(), "missing workload")
    counts = Counter()
    for name, pair in summary.items():
        require(pair.keys() == {"fixed", "family"}, "unpaired input")
        require(pair["fixed"]["owners"] == pair["family"]["owners"], "owner count changed")
        for mode, obs in pair.items():
            categories = obs["categories"]
            loads = sum(n for k, n in categories.items() if k.endswith("_load"))
            cross = categories.get("features_load", 0) + categories.get("both_load", 0)
            require(
                obs["name"] == name
                and obs["mode"] == mode
                and (obs["audits"], obs["regressions"]) == CASES[name]
                and obs["owners"] == obs["loaded"] + obs["computed"] == sum(categories.values())
                and obs["loaded"] == loads
                and 0 <= obs["green_recomputed"] <= obs["computed"]
                and all(type(v) is int and v > 0 for v in categories.values())
                and all(re.fullmatch("[0-9a-f]{64}", obs[k]) for k in HASHES)
                and 0 <= obs["different_resolutions"] <= cross
                and (mode == "family" or not cross)
                and (mode == "fixed" or obs["lanes"] == 1),
                f"invalid {mode} measurement for {name}",
            )
            counts[mode + "_calls"] += obs["computed"]
            counts[mode + "_loads"] += loads
            if mode == "family":
                counts["audits_per_mode"] += obs["audits"]
                counts["regressions_per_mode"] += obs["regressions"]
                counts["owners_per_mode"] += obs["owners"]
                counts["different_requests"] += cross
                counts["different_resolutions"] += obs["different_resolutions"]
                counts["both_changed"] += categories.get("both_load", 0)
                counts["after_gap_or_first"] += categories.get("unpaired_load", 0)
    return dict(counts)


def main(folder):
    path = HERE / "summary.json"
    receipt = json.loads((HERE / "receipt.json").read_text())
    require(
        hashlib.sha256(path.read_bytes()).hexdigest() == receipt["summary_sha256"]
        and receipt["artifacts"].keys() == CASES.keys(),
        "published study changed",
    )
    archived = json.loads(path.read_bytes())
    counts = check(archived)
    require(
        counts
        == {
            "audits_per_mode": 1560,
            "regressions_per_mode": 409,
            "owners_per_mode": 229,
            "different_requests": 43,
            "different_resolutions": 43,
            "both_changed": 14,
            "fixed_calls": 152,
            "fixed_loads": 77,
            "family_calls": 125,
            "family_loads": 104,
            "after_gap_or_first": 61,
        },
        "counts disagree with the report",
    )
    print(json.dumps(counts, sort_keys=True))
    if folder is not None:
        current = {name: json.loads((folder / name / "summary.json").read_text()) for name in CASES}
        print("Rerun", json.dumps(check(current), sort_keys=True))
        for name in CASES:
            for mode in ("fixed", "family"):
                require(
                    measured(archived[name][mode]) == measured(current[name][mode]),
                    f"new compiler measurements differ for {name} {mode}",
                )
        print("All five pairs reproduced the published counters.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--compare", type=Path)
    main(p.parse_args().compare)
