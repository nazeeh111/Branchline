#!/usr/bin/env python3
"""Audit real compiler queries with an empty cache and with reuse between client builds."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation/projects"))
from inputs import CASES, plan_for, prepare, require, source_hashes, write
from owner_events import verify as check_profiles
from project_owners import check, functions
from verify import validate


def read(path):
    return json.loads(path.read_text())


def stamp(root, run):
    if run["status"] == "fail":
        return None
    observations, _ = functions(root / "project-owners" / f"{run['id']}.tsv")
    return {
        key: tuple(f[k] for k in ["kind", "name", "file", "line", "column", "typeck", "borrowck"])
        for key, f in observations.items()
    }


def compare(root, case, execute):
    plan = plan_for(CASES[case])
    require(read(root / "plan.json") == plan, "changed workload")
    reference = {}
    result = {}
    for mode in ("fresh", "shared"):
        folder = root / mode
        rpt = read(folder / "report.json")
        expected = 1 if case == "prost-reflect" else 0
        known = sum(1 << len(plan["features"]) for _ in plan["revisions"])
        require(
            rpt["family"]["plan"] == plan
            and rpt["exit"] == expected
            and rpt["mode"]["trace_projects"]
            and rpt["mode"]["family_cache"] == (mode == "shared")
            and rpt["mode"]["share_features"]
            and rpt["mode"]["audit"]
            and rpt["counts"]["audit_checks"] == known
            and not rpt["study"]["disagreements"]
            and not rpt["counts"]["unknown_builds"]
            and not rpt["counts"]["direct"],
            "incorrect query mode or audit coverage",
        )
        profiles = (
            check_profiles(folder, rpt, collect=execute) if rpt["mode"]["profile_queries"] else {}
        )
        evidence = validate(folder, [], execute)
        owners = check(folder, rpt)
        require(
            owners["functions"]
            == owners["loaded"] + owners["computed"]
            == owners["borrowck_computed"]
            and bool(owners["loaded"]) == (mode == "shared"),
            "unexpected provider accounting",
        )
        values = {}
        for run in rpt["runs"]:
            if run["role"] != "direct":
                continue
            key = (run["revision"], tuple(run["project_unit"]["features"]))
            require(key not in values, "repeated effective library")
            values[key] = (
                run["status"],
                sorted(run["resolved"]),
                sorted({d["code"] for d in run["diagnostics"]}),
                stamp(folder, run),
            )
        if mode == "fresh":
            reference = values
        else:
            require(
                reference == values,
                "a compiler function's identity, verdict or answer changed with caching",
            )
        require(
            len(values)
            == {"syn-defaults": 8, "syn-explicit": 32, "serde-json": 16, "prost-reflect": 24}[case],
            "wrong effective workload",
        )
        seen = {}
        for audit in rpt["study"]["audit"]:
            row = rpt["runs"][audit["run"]]
            require(
                row["status"] == audit["predicted"]
                and row["status"] in ("pass", "fail")
                and not row["wrapper"]
                and not row.get("project_unit"),
                "missing independent ordinary build",
            )
            ri, mask = audit["revision"], audit["mask"]
            expected = ["E0603"] if case == "prost-reflect" and ri == 1 else []
            require(
                sorted({d["code"] for d in row["diagnostics"]}) == expected,
                "unexpected ordinary result",
            )
            seen[ri, mask] = row["status"]
        require(len(seen) == known, "incomplete per-mask evidence")
        result[mode] = dict(
            **owners, **profiles, requests=known, units=len(values), witnesses=evidence["witnesses"]
        )
        print(
            "::notice title="
            + case
            + " "
            + mode
            + "::"
            + json.dumps(result[mode], separators=(",", ":")),
            flush=True,
        )
    return result


def run(work, case, binary, driver):
    sources = prepare(work, CASES[case], None, None)
    study = work / "receipts"
    study.mkdir()
    write(study / "plan.json", plan_for(CASES[case]))
    for mode in ("fresh", "shared"):
        cmd = [
            binary,
            "check",
            study / "plan.json",
            "--out",
            study / mode,
            "--share-features",
            "--audit",
            "--trace-projects",
            "--profile-queries",
            "--driver",
            driver,
        ]
        if mode == "shared":
            cmd.append("--family-cache")
        status = subprocess.run(cmd, capture_output=True, text=True)
        if status.returncode != (1 if case == "prost-reflect" else 0):
            path = study / mode / "report.json"
            if path.is_file():
                data = read(path)
                print([x["detail"] for x in data["runs"] if x["status"] == "unknown"][:3])
                print(data["counts"])
            raise ValueError(
                f"unexpected exit {status.returncode} {status.stderr[-550:]} {status.stdout[-350:]}"
            )
    stats = compare(study, case, True)
    require(sources == source_hashes(work), "client source changed")
    write(study / "summary.json", stats)
    return study


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", choices=CASES)
    p.add_argument("output", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--driver", type=Path)
    args = p.parse_args()
    if args.binary:
        require(
            args.driver and not args.output.exists(), "need both tools and a fresh output directory"
        )
        with tempfile.TemporaryDirectory(prefix="branchline-projects-") as tmp:
            dest = run(Path(tmp).resolve(), args.case, args.binary.resolve(), args.driver.resolve())
            shutil.copytree(dest, args.output, ignore=shutil.ignore_patterns("profiles"))
    checked = compare(args.output, args.case, False)
    require(checked == read(args.output / "summary.json"), "summary inconsistent after relocation")
