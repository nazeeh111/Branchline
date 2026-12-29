#!/usr/bin/env python3
"""Compute the paired, equal-coverage totals for the whole-library compiler study."""

import json
import math
import statistics
from collections import Counter
from pathlib import Path

RELEASE = Path(__file__).resolve().parents[1] / "releases/v0.5.0"
MODES = ("fresh", "shared", "locality")
ARMS = (*MODES, "grouped")
CASES = {"syn-defaults": 256, "syn-explicit": 32, "serde-json": 32, "prost-reflect": 24}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def aggregate(owners, timing):
    require(owners.keys() == timing.keys() == CASES.keys(), "unexpected workloads")
    profiles = {mode: Counter() for mode in MODES}
    cpu = [Counter() for _ in range(4)]
    for name, requests in CASES.items():
        counts = owners[name]
        require(counts.keys() == set(MODES), "missing compiler mode")
        for mode in MODES:
            row = counts[mode]
            require(
                row["requests"] == requests
                and row["units"] == counts["fresh"]["units"]
                and row.get("failed", 0)
                == row["witnesses"]
                == (8 if name == "prost-reflect" else 0)
                and row["functions"]
                == counts["fresh"]["functions"]
                == row["profiled"]
                == row["computed"] + row["loaded"]
                == row["borrowck_computed"]
                and row["profiled_loads"] == row["loaded"]
                and row["truncated"] == 0
                and 0 <= row.get("paired", 0) <= row["loaded"],
                "inconsistent observations for " + name + " " + mode,
            )
            profiles[mode].update(row)
        trials = timing[name]["trials"]
        require(len(trials) == len(cpu), "expected four complete trials")
        for total, trial in zip(cpu, trials):
            require(
                trial.keys() == set(ARMS)
                and all(math.isfinite(x) and x > 0 for x in trial.values()),
                "nonpositive duration or missing arm",
            )
            total.update(trial)
        require(
            timing[name]["relative_throughput"]
            == {
                arm: statistics.median(t[arm] / t["locality"] for t in trials)
                for arm in ARMS
                if arm != "locality"
            },
            "wrong per-workload median",
        )
    for row in profiles.values():
        row["unpaired"] = row["loaded"] - row["paired"]
    comparisons = {}
    for arm in ARMS:
        rates = [sum(CASES.values()) * 3600 / t[arm] for t in cpu]
        ratio = [t[arm] / t["locality"] for t in cpu]
        comparisons[arm] = dict(
            median_verdicts_per_cpu_hour=statistics.median(rates),
            locality_over_arm=dict(
                median=statistics.median(ratio), low=min(ratio), high=max(ratio)
            ),
        )
    return dict(profiles=profiles, cpu_seconds=cpu, throughput=comparisons)


def main():
    files = [json.loads((RELEASE / name).read_text()) for name in ("owners.json", "timing.json")]
    print(json.dumps(aggregate(*files), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
