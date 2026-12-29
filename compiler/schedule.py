#!/usr/bin/env python3
"""Measure query scheduling with paired trials and an independent grouped Cargo arm."""

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation/projects"))
import check
import control
from client_study import read, stamp, travel
from inputs import CASES, HERE, digest, plan_for, prepare, require, source_hashes, write
from project_owners import check as counts
from query_values import masks
from verify import validate

PIN = "b90dc1e597db0bbc0cab0eccb39747b1a9d7e607"
# Balanced four-period design. Each mode appears once in each position and
# follows every other mode exactly once across the four trials.
ORDERS = [
    ["grouped", "fresh", "locality", "shared"],
    ["fresh", "shared", "grouped", "locality"],
    ["shared", "locality", "fresh", "grouped"],
    ["locality", "grouped", "shared", "fresh"],
]


def version(binary):
    return subprocess.check_output([binary, "-vV"], text=True).strip()


def run(name, binary, driver, work, root):
    case = CASES[name]
    hashes = prepare(work, case, None, None)
    root.mkdir()
    write(root / "plan.json", plan_for(case))
    paths = [control.project(work, case, i) for i in range(len(case["versions"]))]
    mapping = control.observe(work, case, paths)
    write(root / "graph.json", mapping)
    tools = dict(rustc=version("rustc"), cargo=version("cargo"))
    require(PIN in tools["rustc"] and version(driver) == tools["rustc"], "wrong pinned driver")
    write(
        root / "metadata.json",
        dict(
            case=name,
            toolchain=tools,
            binary=digest(binary),
            driver=digest(driver),
            sources=hashes,
            graph=digest(root / "graph.json"),
            packages=digest(HERE / "packages.json"),
            cases=digest(HERE / "cases.json"),
        ),
    )
    for i, order in enumerate(ORDERS):
        trial = root / str(i)
        trial.mkdir()
        recorded = {}
        for arm in order:
            print(name, i, arm, flush=True)
            with tempfile.TemporaryDirectory(prefix="target-", dir=work) as tmp:
                target = Path(tmp)
                if arm == "grouped":
                    recorded[arm] = control.measure("grouped", target, paths, case, mapping)
                    continue
                out = trial / arm
                cmd = [
                    binary,
                    "check",
                    "plan.json",
                    "--out",
                    out,
                    "--driver",
                    driver,
                    "--share-features",
                    "--trace-projects",
                ]
                if arm != "fresh":
                    cmd.append("--family-cache")
                if arm == "locality":
                    cmd.append("--locality")
                proc, timing = control.invoke(root, cmd, target, (0, 1))
                recorded[arm] = dict(
                    exit=proc.returncode, report=digest(out / "report.json"), **timing
                )
        write(trial / "commands.json", dict(order=order, arms=recorded))
    require(source_hashes(work) == hashes, "modified study inputs")
    write(root / "summary.json", audit(root, name, replay=True))


def native(folder, arm, entry, meta, case, graph, execute):
    doc = read(folder / "report.json")
    mode = doc["mode"]
    require(
        digest(folder / "report.json") == entry["report"]
        and doc["toolchain"] == meta["toolchain"]
        and doc["family"]["plan"] == plan_for(case)
        and doc["exit"] == entry["exit"] in (0, 1)
        and mode["trace_projects"]
        and mode["native_driver"]
        and mode["share_features"]
        and mode["family_cache"] == (arm != "fresh")
        and mode["locality"] == (arm == "locality")
        and not any(
            mode[k]
            for k in (
                "profile_queries",
                "online",
                "cargo_incremental",
                "direct",
                "audit",
                "repair",
                "attribute",
                "observe_types",
            )
        )
        and not doc["counts"]["unknown_builds"]
        and not doc["counts"]["unresolved_comparisons"],
        "wrong compiler or timing mode",
    )
    validate(folder, [], execute)
    answers = {}
    table = []
    diagram = dict(features=case["flags"], decision_nodes=doc["family"]["decision_nodes"])
    for ri, world in enumerate(doc["study"]["worlds"]):
        resolution, owners = control.groups(case, ri, graph[ri])
        require(
            world["revision"] == ri and len(world["facts"]) == len(set(owners)),
            "missing or redundant effective compile",
        )
        row = [None] * len(resolution)
        for fact in world["facts"]:
            r = doc["runs"][fact["run"]]
            unit = r["project_unit"]
            key = (ri, tuple(unit["features"]))
            require(
                fact["kind"] == "project"
                and key not in answers
                and r["status"] in ("pass", "fail"),
                "not a unique effective project observation",
            )
            answers[key] = stamp(folder, r)
            for m in masks(diagram, fact["guard"]):
                client, dep = resolution[m]
                require(
                    row[m] is None and key[1] == client and sorted(r["resolved"]) == list(dep),
                    "compiler features do not agree with stock resolution",
                )
                row[m] = sorted({e["code"] for e in r["diagnostics"]})
        require(None not in row, "incomplete verdict vector")
        table.append(row)
    receipt = counts(folder, doc)
    require(
        receipt["computed"] + receipt.get("loaded", 0) == receipt["functions"]
        and bool(receipt.get("loaded", 0)) == (arm != "fresh"),
        "invalid query counts",
    )
    timing = check.cost([entry])
    return table, answers, dict(**timing, **travel(doc), **receipt)


def audit(root, name, replay=False):
    case = CASES[name]
    graph = read(root / "graph.json")
    meta = read(root / "metadata.json")
    require(
        meta["case"] == name
        and PIN in meta["toolchain"]["rustc"]
        and "x86_64-unknown-linux-gnu" in meta["toolchain"]["rustc"]
        and meta["packages"] == digest(HERE / "packages.json")
        and meta["cases"] == digest(HERE / "cases.json")
        and read(root / "plan.json") == plan_for(case)
        and meta["graph"] == digest(root / "graph.json"),
        "different experiment inputs",
    )
    baseline = None
    trials = []
    previous_table = None
    for i, order in enumerate(ORDERS):
        trial = root / str(i)
        d = read(trial / "commands.json")
        require(d["order"] == order and sorted(d["arms"]) == sorted(order), "arm or order drift")
        reference, cost = check.control(case, "grouped", graph, d["arms"]["grouped"])
        require(previous_table is None or previous_table == reference, "control nondeterminism")
        previous_table = reference
        result = {"grouped": cost}
        for arm in ("fresh", "shared", "locality"):
            table, answers, record = native(
                trial / arm, arm, d["arms"][arm], meta, case, graph, replay and i == 0
            )
            require(table == reference, "disagreement with an independently compiled client")
            if baseline is None:
                baseline = answers
            require(answers == baseline, "query key, source span or value changed")
            result[arm] = record
        trials.append(result)
    require(len(trials) == 4, "incomplete rotations")
    requests = len(case["versions"]) * (1 << len(case["flags"]))
    failures = sum(bool(diagnostics) for row in previous_table for diagnostics in row)
    require(failures == (8 if name == "prost-reflect" else 0), "unexpected failure count")
    median = {
        k: statistics.median(t[k]["cpu"] / t["locality"]["cpu"] for t in trials)
        for k in ("shared", "fresh", "grouped")
    }
    return dict(
        requests=requests,
        failures=failures,
        units=len(baseline),
        trials=trials,
        relative_throughput=median,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", choices=CASES)
    p.add_argument("output", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--driver", type=Path)
    args = p.parse_args()
    if args.binary:
        require(
            args.driver and not args.output.exists(), "need a driver and fresh output directory"
        )
        with tempfile.TemporaryDirectory(prefix="schedule-") as tmp:
            work = Path(tmp).resolve()
            root = work / "measurements"
            run(args.case, args.binary.resolve(), args.driver.resolve(), work, root)
            shutil.copytree(root, args.output, ignore=shutil.ignore_patterns("report.html"))
    evidence = audit(args.output, args.case)
    require(evidence == read(args.output / "summary.json"), "different timing summary")
    for i, entry in enumerate(evidence["trials"]):
        print(
            "Trial",
            args.case,
            i,
            [(k, round(v["cpu"], 5), v.get("loaded")) for k, v in entry.items()],
        )
    print(
        "::notice title=Times::"
        + json.dumps(
            [
                args.case,
                evidence["relative_throughput"],
                [{k: v["cpu"] for k, v in t.items()} for t in evidence["trials"]],
            ],
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            "::error title=Schedule::"
            + str(exc).replace("%", "%25").replace("\\r", " ").replace("\n", " ")[:1100]
        )
        raise
