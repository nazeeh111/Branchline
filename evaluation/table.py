#!/usr/bin/env python3
"""Recompute the paired table from per-build observations, with no speed threshold."""

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

from suite import HERE, PACKAGES
from verify import require, validate


def summarize(directory, repetitions, arms):
    rows = []
    binaries = set()
    require(
        repetitions > 0 and len(set(arms)) == len(arms) and bool(arms),
        "invalid trial or method list",
    )
    for trial in range(1, repetitions + 1):
        for name in PACKAGES:
            root = directory / f"{name}-branchline-{trial}"
            timing = json.loads((root / "timing.json").read_text())
            plan = HERE / "plans" / f"{name}.json"
            require(
                hashlib.sha256(plan.read_bytes()).hexdigest() == timing["plan_sha256"],
                "changed plan",
            )
            paths = [directory / f"{name}-{a}-{trial}.json" for a in arms]
            binaries.add(timing["binary_sha256"])
            require(len(binaries) == 1, "binary drift across trials")
            check = validate(root, paths, False, arms=arms)
            require(
                all(c["same_incremental"] for c in check["controls"]), "incremental modes differ"
            )
            times = {a: c["cpu_seconds"] for a, c in zip(arms, check["controls"])}
            times["branchline"] = timing["cpu_seconds"]
            require(all(v > 0 for v in times.values()), "nonpositive time")
            vals = check["comparisons"]
            rows.append(
                dict(
                    case=name,
                    trial=trial,
                    builds=sum(check["builds"].values()),
                    regressions=vals.get("regressed", 0),
                    retained=vals.get("retained", 0),
                    still_failing=vals.get("still_failing", 0),
                    cpu=times,
                )
            )
    groups = {name: [name] for name in PACKAGES}
    groups["compatible"] = ["arrayvec", "bytes", "once_cell-clean"]
    groups["primary"] = [*groups["compatible"], "itoa"]
    results = {}
    for label, names in groups.items():
        subset = [r for r in rows if r["case"] in names]
        trials = []
        for k in range(1, repetitions + 1):
            sample = [r for r in subset if r["trial"] == k]
            sums = {arm: sum(r["cpu"][arm] for r in sample) for arm in [*arms, "branchline"]}
            trials.append(
                dict(
                    cpu=sums,
                    builds=sum(r["builds"] for r in sample),
                    regressions=sum(r["regressions"] for r in sample),
                )
            )
        require(
            len({(s["builds"], s["regressions"]) for s in trials}) == 1,
            "verdict drift across trials",
        )
        ratios = {arm: [t["cpu"][arm] / t["cpu"]["branchline"] for t in trials] for arm in arms}
        results[label] = dict(
            builds=trials[0]["builds"],
            regressions=trials[0]["regressions"],
            median_cpu={
                arm: median(t["cpu"][arm] for t in trials) for arm in [*arms, "branchline"]
            },
            relative_rate={
                a: {"median": median(q), "min": min(q), "max": max(q)} for a, q in ratios.items()
            },
        )
    return {"repetitions": repetitions, "arms": arms, "trials": rows, "summary": results}


def markdown(data):
    arms = data["arms"]
    text = [
        "# Verified build coverage",
        "",
        f"Each trial checked every assignment. Times are median child CPU seconds over {data['repetitions']} trials. Each ratio is the median paired throughput ratio.",
        "",
        "| Plan | Builds | New breaks | Branchline | "
        + " | ".join(f"{a} | vs {a}" for a in arms)
        + " |",
        "|---|---:|---:|---:|" + "---:|---:|" * len(arms),
    ]
    for name, s in data["summary"].items():
        t = s["median_cpu"]
        row = f"| {name} | {s['builds']} | {s['regressions']} | {t['branchline']:.2f} |"
        for arm in arms:
            row += f" {t[arm]:.2f} | {s['relative_rate'][arm]['median']:.2f}× |"
        text.append(row)
    text += [
        "",
        "The compatible subset includes arrayvec, bytes and once_cell-clean. The primary total adds the itoa major migration. The mixed once_cell control is separate. Builds count both sides of each assignment. New breaks count assignment pairs.",
        "",
    ]
    return "\n".join(text)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    p.add_argument("--repetitions", type=int, default=3)
    p.add_argument("--arms", nargs="+", default=["hack", "workspace"])
    p.add_argument("--save", action="store_true")
    args = p.parse_args()
    summary = summarize(args.directory, args.repetitions, args.arms)
    md = markdown(summary)
    print(md)
    if args.save:
        (args.directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        (args.directory / "RESULTS.md").write_text(md)
