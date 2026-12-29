#!/usr/bin/env python3
"""Recompute published CPU ratios without loading the study runner or Cargo."""

import hashlib
import json
import math
from pathlib import Path
from statistics import median

from verify import require

HERE = Path(__file__).resolve().parent
CASES = {
    "syn-defaults": (256, 8),
    "syn-explicit": (32, 32),
    "serde-json": (32, 16),
    "prost-reflect": (24, 24),
}
ARMS = ("branchline", "hack", "grouped")


def read(path):
    return json.loads(path.read_text())


def recompute():
    root = HERE / "results/projects-04"
    release = HERE.parent / "releases/v0.4.0"
    source = read(release / "studies.json")["studies"]
    summary = read(release / "projects.json")
    require(summary.keys() == CASES.keys(), "wrong project workloads")
    pooled = {arm: [0.0] * 3 for arm in ARMS}
    for case, (requests, effective) in CASES.items():
        file = root / (case + ".json")
        wanted = source["project-" + case]
        require(
            hashlib.sha256(file.read_bytes()).hexdigest() == wanted["summary_sha256"],
            "changed archive summary",
        )
        data = read(file)
        rows = data.pop("raw")
        require(
            data == summary[case]
            and len(rows) == data["trials"] == 3
            and len({r["measurements"] for r in rows}) == 3,
            "missing or repeated trial",
        )
        errors = [0, 8, 0] if case == "prost-reflect" else [0, 0]
        for trial, row in enumerate(rows):
            for k, v in dict(
                requests=requests,
                effective=effective,
                representatives=effective,
                regressions=sum(errors),
                failures_per_revision=errors,
                cargo_checks=effective + 4 * sum(errors),
            ).items():
                require(data[k] == row[k] == v, "changed scope, diagnostic history or work counts")
            for arm in ARMS:
                for dimension in ("cpu", "wall"):
                    x = row["costs"][arm][dimension]
                    require(math.isfinite(x) and x > 0, "invalid duration")
                pooled[arm][trial] += row["costs"][arm]["cpu"]
        for arm in ARMS:
            seconds = median(t["costs"][arm]["cpu"] for t in rows)
            require(
                data["cpu_seconds"][arm] == seconds
                and data["per_cpu_hour"][arm] == requests * 3600 / seconds
                and data["effective_per_cpu_hour"][arm] == effective * 3600 / seconds,
                "incorrect coverage rate",
            )
            if arm != "branchline":
                t = [r["costs"][arm]["cpu"] / r["costs"]["branchline"]["cpu"] for r in rows]
                require(
                    data["speedup"][arm] == dict(median=median(t), low=min(t), high=max(t)),
                    "incorrect paired ratio",
                )
    require(
        sum(a for a, b in CASES.values()) == 344 and sum(b for a, b in CASES.values()) == 80,
        "wrong total scope",
    )
    print(
        "Verified 12 whole-project timing records, 344 requests and 80 effective builds per trial."
    )
    for arm in ARMS[1:]:
        ratios = [p / b for p, b in zip(pooled[arm], pooled["branchline"], strict=True)]
        print(
            arm,
            "median ratio of summed trial CPU",
            round(median(ratios), 4),
            "range",
            round(min(ratios), 4),
            round(max(ratios), 4),
        )


if __name__ == "__main__":
    recompute()
