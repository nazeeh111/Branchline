#!/usr/bin/env python3
"""Cross-check query guards and the per-owner provider hook on three schedules."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))
from query_graph import check_all, crosscheck, provider_events, read  # noqa: E402
from revisions import check_sets, expectation, inputs  # noqa: E402
from verify import require, validate  # noqa: E402


def output(path, value):
    with path.open("x") as f:
        print(json.dumps(value, indent=2, sort_keys=True), file=f)


def run(binary, driver, plan, out, series):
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
        status = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
        print(status.stdout[-280:], flush=True)
        if status.returncode != 1:
            if (out / "report.json").exists():
                print(
                    [
                        r["detail"]
                        for r in read(out / "report.json")["runs"]
                        if r["status"] == "unknown"
                    ][:6]
                )
            raise ValueError(f"unexpected status {status.returncode}")
    report = read(out / "report.json")
    missing = [r["detail"] for r in report["runs"] if r["status"] == "unknown"]
    require(not missing, f"incomplete compiler results: {missing[:4]}")
    proof = validate(out, [], bool(binary))
    require(
        report["family"]["plan"]["revisions"] == read(plan)["revisions"]
        and report["mode"]["native_driver"]
        and report["mode"]["trace_queries"]
        and report["mode"]["profile_queries"]
        and not report["study"]["disagreements"]
        and proof["audits"] == (544 if series else 120)
        and proof["comparisons"]
        == (dict(regressed=246, retained=266) if series else dict(regressed=3, retained=77)),
        "incorrect control totals",
    )
    stats = check_all(out, report)
    if binary:
        output(out / "providers.json", provider_events(out))
        if series:
            output(
                out / "frontier.json",
                json.loads(subprocess.check_output([binary, "frontier", out, "--json"])),
            )
    verified = crosscheck(out, report, read(out / "providers.json"))
    require(
        verified == stats["owners"]
        and stats["shared_by_items"]
        and stats["shared_by_clients"]
        and stats["typeck_loaded"] + stats["typeck_computed"]
        == verified
        == stats["borrowck_computed"],
        "incomplete provider measurements",
    )
    if series:
        check_sets(report, read(out / "frontier.json"), expectation())
    result = dict(
        **stats,
        audits=proof["audits"],
        regressions=proof["comparisons"]["regressed"],
        reads=sum(len(r.get("compiler_reads", [])) for r in report["runs"]),
    )
    print("GRAPH_STUDY", out.name, json.dumps(result, sort_keys=True), flush=True)
    return result


def study(root, binary, driver):
    if binary:
        root.mkdir(parents=True, exist_ok=False)
    folder = root / "series"
    inputs(folder, bool(binary))
    original = read(folder / "plan.json")
    reverse = dict(
        original, revisions=[original["revisions"][0], *reversed(original["revisions"][1:])]
    )
    if binary:
        output(folder / "reverse.json", reverse)
    require(read(folder / "reverse.json") == reverse, "wrong revision order")
    results = {
        "pulse": run(binary, driver, ROOT / "examples/pulse/plan.json", root / "pulse", False)
    }
    for label, plan in [("forward", "plan.json"), ("reverse", "reverse.json")]:
        results[label] = run(binary, driver, folder / plan, folder / label, True)
    if binary:
        output(root / "summary.json", results)
    require(read(root / "summary.json") == results, "summary changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--driver", type=Path)
    args = parser.parse_args()
    require(bool(args.binary) == bool(args.driver), "need both tools")
    study(args.out.resolve(), args.binary, args.driver)
