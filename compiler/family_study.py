#!/usr/bin/env python3
"""Measure actual rustc loads when adjacent compiler inputs have different features."""

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path

from trace_study import (
    ROOT,
    check_all,
    check_sets,
    crosscheck,
    expectation,
    inputs,
    output,
    provider_events,
    read,
    require,
    validate,
)
from verify import expression

SCHEDULES = {
    "pulse": (120, 3),
    "arrayvec": (512, 64),
    "bytes": (256, 64),
    "once_cell-clean": (128, 32),
    "series": (544, 246),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def partition(report):
    """Independent, complete table. Include actual diagnostics, not just counts."""
    f = report["family"]
    order = f["plan"]["features"]
    plan = f["plan"]
    audit = {}
    for a in report["study"]["audit"]:
        key = (a["client"], a["target"], a["revision"], a["mask"])
        obs = report["runs"][a["run"]]
        require(
            a["observed"] == a["predicted"] in ("pass", "fail") and key not in audit,
            "unknown or mismatched audit",
        )
        codes = sorted(set(d["code"] for d in obs["diagnostics"]))
        audit[key] = (a["observed"], codes, obs["resolved"])
    for ci, c in enumerate(plan["consumers"]):
        for m in range(1 << len(order)):
            enabled = [name for i, name in enumerate(order) if m & (1 << i)]
            active = expression(plan["support"], enabled) and expression(c["support"], enabled)
            for ri in range(len(plan["revisions"])):
                for ti in range(len(plan["targets"])):
                    require(((ci, ti, ri, m) in audit) == active, "lost assignment")
    return audit


def classify(out, report):
    prior = {}
    keys = {}
    effects = Counter()
    evidence = []
    family = report["mode"]["family_cache"]
    for run in report["runs"]:
        if run["role"] != "batch":
            require(run["lane"] is None, "ordinary control entered a shared compiler directory")
            continue
        lane = run["lane"]
        lane_input = (
            (run["target"],)
            if family
            else (run["target"], tuple(run["requested"]), tuple(run["items"]))
        )
        require(lane == keys.setdefault(lane_input, len(keys)), "wrong cache partition")
        previous = prior.pop(lane, None)
        # A failed or unavailable session breaks the chain. Do not credit any
        # later load to a particular input across that boundary.
        if run["status"] != "pass":
            continue
        graph = read(out / "query-graphs" / (str(run["id"]) + ".json"))
        roots = {}
        for owner in graph["roots"]:
            item = owner["query"]
            node = graph["nodes"][owner["typeck"]]
            roots[item] = node["key"]
            if previous is None:
                effects["unpaired_load" if node["loaded"] else "unpaired_compute"] += 1
                continue
            old, identities = previous
            if identities.get(item) != node["key"]:
                require(
                    not node["loaded"],
                    "cache loaded an owner absent from the previous successful batch",
                )
                effects["new_item"] += 1
                continue
            feature = run["requested"] != old["requested"]
            revision = run["revision"] != old["revision"]
            kind = (
                "both"
                if feature and revision
                else "features"
                if feature
                else "revisions"
                if revision
                else "same"
            )
            loaded = node["loaded"]
            effects[kind + ("_load" if loaded else "_compute")] += 1
            if feature:
                require(family, "changed request in a fixed lane")
                if loaded:
                    evidence.append(
                        dict(
                            previous=old["id"],
                            current=run["id"],
                            item=item,
                            key=node["key"],
                            before=old["requested"],
                            after=run["requested"],
                            revisions=[old["revision"], run["revision"]],
                            typeck=owner["typeck"],
                            guards=[
                                a["guard"] for a in run["compiler_reads"] if a["query"] == item
                            ],
                        )
                    )
        prior[lane] = (run, roots)
    return len(keys), dict(effects), evidence


def test(name, mode, plan, out, binary, driver):
    if binary:
        cmd = [
            binary,
            "check",
            plan,
            "--out",
            out,
            "--driver",
            driver,
            "--incremental",
            "--audit",
            "--trace-queries",
            "--profile-queries",
            "--max-checks",
            "5000",
            "--max-witnesses",
            "256",
        ]
        if mode == "family":
            cmd.append("--family-cache")
        status = subprocess.run(cmd, capture_output=True, text=True)
        if status.returncode != 1:
            print(status.stdout[-420:], status.stderr[-420:], flush=True)
            if (out / "report.json").is_file():
                print(
                    [
                        r["detail"]
                        for r in read(out / "report.json")["runs"]
                        if r["status"] == "unknown"
                    ][:8],
                    flush=True,
                )
        require(status.returncode == 1, "expected confirmed regressions")
    data = read(out / "report.json")
    require(
        data["mode"]["family_cache"] == (mode == "family")
        and data["mode"]["profile_queries"]
        and data["mode"]["incremental"]
        and data["mode"]["trace_queries"]
        and data["mode"]["audit"]
        and data["family"]["plan"]["revisions"] == read(plan)["revisions"],
        "wrong setting or plan",
    )
    bad = [(r["id"], r["detail"]) for r in data["runs"] if r["status"] == "unknown"]
    require(not bad, f"unknown batch {name} {mode} {bad[:4]}")
    result = validate(out, [], bool(binary))
    states = partition(data)
    require(
        not data["study"]["skipped_audits"]
        and not data["study"]["disagreements"]
        and len(states) == result["audits"] == SCHEDULES[name][0]
        and result["comparisons"]["regressed"] == SCHEDULES[name][1],
        "different audited workload",
    )
    if binary:
        output(out / "providers.json", provider_events(out))
        if name == "series":
            output(
                out / "frontier.json",
                json.loads(subprocess.check_output([binary, "frontier", out, "--json"])),
            )
    stats = check_all(out, data)
    matched = crosscheck(out, data, read(out / "providers.json"))
    if name == "series":
        check_sets(data, read(out / "frontier.json"), expectation())
    lanes, categories, transfers = classify(out, data)
    require(
        sum(categories.values()) == matched == stats["owners"]
        and sum(v for k, v in categories.items() if k.endswith("_load")) == stats["typeck_loaded"],
        "lost owner",
    )
    if binary:
        output(out / "loads.json", transfers)
    require(read(out / "loads.json") == transfers, "different load trace")
    info = dict(
        name=name,
        mode=mode,
        lanes=lanes,
        owners=matched,
        computed=stats["typeck_computed"],
        loaded=stats["typeck_loaded"],
        green_recomputed=stats["green_recomputed"],
        audits=result["audits"],
        regressions=result["comparisons"]["regressed"],
        categories=categories,
        report=digest(out / "report.json"),
        graph_loads=digest(out / "loads.json"),
        providers=digest(out / "providers.json"),
    )
    print("CROSS_RESULT", json.dumps(info, separators=(",", ":")), flush=True)
    return states, info


def study(name, root, binary, driver):
    if name == "series":
        inputs(root, bool(binary))
        plan = root / "plan.json"
    else:
        if binary:
            root.mkdir(parents=True, exist_ok=False)
        plan = (
            ROOT / "examples/pulse/plan.json"
            if name == "pulse"
            else ROOT / "evaluation/plans" / (name + ".json")
        )
    baseline = None
    info = {}
    for mode in ["fixed", "family"]:
        states, info[mode] = test(name, mode, plan, root / mode, binary, driver)
        if baseline is not None:
            require(states == baseline, "a pass/fail, feature or diagnostic differed")
        baseline = states
    require(info["family"]["owners"] == info["fixed"]["owners"], "different owner workload")
    if binary:
        output(root / "summary.json", info)
    require(read(root / "summary.json") == info, "changed summary")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--case", choices=list(SCHEDULES), required=True)
    p.add_argument("--binary", type=Path)
    p.add_argument("--driver", type=Path)
    args = p.parse_args()
    require(bool(args.binary) == bool(args.driver), "need the compiler and driver together")
    study(args.case, args.out.resolve(), args.binary, args.driver)
