#!/usr/bin/env python3
"""Validate a preflight directory. Optionally compile trusted exported inputs."""

import argparse
import copy
import json
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from sources import check, git, restore, selection, snapshot
from sources import verify as verify_sources
from verify import ROOT, identity, replay, require, validate

PHASES = ["preflight-original", "preflight-patched", "preflight-reverse"]
STATES = ["regressed", "retained", "repaired", "still_failing", "unresolved"]


def read(path):
    return json.loads(path.read_text())


def errors(run):
    return {identity(d) for d in run["diagnostics"] if d["query"] in run["items"]}


def row_data(report, comparison):
    rows = report["comparisons"]
    base = comparison["comparisons"]
    require(
        len(rows) == len(base) == len(comparison["family"]["plan"]["consumers"]), "omitted consumer"
    )
    for row, expected in zip(rows, base, strict=True):
        require(
            row["client"] == expected["client"]
            and row["target"] == expected["target"]
            and expected["support"]["count"] == 1
            and row["features"] == expected["support"]["minimum"]
            and all(row[k] == expected[k]["count"] for k in STATES)
            and sum(row[k] for k in STATES) == 1,
            "different caller outcome",
        )
    for k, v in [("regressions", "regressed"), ("unresolved", "unresolved")]:
        require(report[k] == sum(row[v] for row in rows), "incorrect count")
    require(report["checks"] == comparison["counts"]["cargo_checks"], "undercounted comparison")


def inspect_traces(root, report, comparison, compile_projects):
    requested = [(row, w) for row in comparison["comparisons"] for w in row["witnesses"]]
    if comparison["exit"] == 4:
        require(not report["traces"], "quarantined attribution")
        return None, set()
    require(len(report["traces"]) == len(requested), "dropped witness")
    chosen = set()
    basis = None
    for i, ((row, w), entry) in enumerate(zip(requested, report["traces"], strict=True)):
        require(
            entry["client"] == row["client"]
            and entry["target"] == row["target"]
            and entry["witness"] == w["path"]
            and entry["diagnostic"] == w["diagnostic"]
            and entry["features"] == w["features"],
            "wrong witness",
        )
        if "report" not in entry:
            require(
                entry["reason"] and not entry["rollback"] and "file" not in entry,
                "unsupported trace attributed a patch",
            )
            continue
        relative = f"traces/{i:04}"
        require(entry["report"] == relative, "unexpected trace path")
        path = root / relative
        d = validate(read(path / "report.json"))
        require(
            d["exit"] == entry["exit"]
            and d["source_only"]
            and d["units"] == "items"
            and d["source_mode"] == "direct"
            and d["witness"]["diagnostic"] == w["diagnostic"]
            and d["witness"]["caller_features"]["active"] == w["features"]
            and d["witness"]["features"] == comparison["runs"][w["after"]]["requested"]
            and d["package"] == report["package"]
            and d["budget"] == report["trace_budget"]
            and len(d["runs"]) == entry["checks"]
            and len(d["edits"]) == entry["edits"]
            and d["profiles"][0]["unresolved"] == entry["unresolved"],
            "wrong search evidence",
        )
        verify_sources(path, root / "inputs/before", root / "inputs/after", compile_projects)
        if compile_projects:
            replay(path, d)
        found = next((p for p in d["patches"] if p["file"]), None)
        if found is None:
            require(not entry["rollback"] and "file" not in entry, "unverified patch used")
            continue
        require(
            entry["rollback"] == found["edits"]
            and entry["file"] == found["file"]
            and entry["changes"] == [d["edits"][j] for j in found["edits"]],
            "changed intervention",
        )
        if basis is None:
            basis = d["edits"]
        require(basis == d["edits"], "inconsistent source coordinates")
        chosen.update(entry["rollback"])
    return basis, chosen


def check_record(record, comparison, chosen):
    plan = comparison["family"]["plan"]
    union = record["combined"]
    require(
        union.get("file") == "combined.patch"
        and union["edits"] == sorted(chosen)
        and chosen
        and record["exit"] == 1
        and not record["unresolved"]
        and comparison["exit"] == 1
        and not comparison["study"]["skipped_audits"]
        and not comparison["study"]["disagreements"]
        and not record["discovery"]["partial"]
        and not union.get("reason")
        and union["rustc"] == comparison["toolchain"]["rustc"],
        "ineligible release gate",
    )
    clients = plan["consumers"]
    rows = {r["client"]: r for r in record["comparisons"]}
    eligible = [i for i, c in enumerate(clients) if not rows[c["id"]]["still_failing"]]
    goals, runs = union["goals"], union["runs"]
    require(
        [g["client"] for g in goals] == eligible
        and len(clients) - len(goals) == union["excluded"]
        and len(runs) == 3 * len(eligible)
        and goals,
        "protected set mismatch",
    )
    for j, g in enumerate(goals):
        i = g["client"]
        row = rows[clients[i]["id"]]
        active = row["features"]
        mask = sum(1 << k for k, n in enumerate(plan["features"]) if n in active)
        require(
            g["mask"] == mask and g["trials"] == [j + k * len(goals) for k in range(3)],
            "wrong slot or features",
        )
        control = comparison["runs"][g["reference"]]
        require(
            control["id"] == g["reference"]
            and control["role"] in ("direct", "audit")
            and not control["wrapper"]
            and control["client"] == i
            and control["revision"] == "candidate"
            and control["target"] == row["target"]
            and control["local"] == active
            and control["status"] == ("fail" if row["regressed"] else "pass"),
            "unbound candidate evidence",
        )
        require(len(control["items"]) == 1, "expected a single generated caller")
        (pkg,) = [
            p
            for p in tomllib.loads(g["lock"])["package"]
            if p["name"] == record["package"] and "source" not in p
        ]
        require(pkg["version"] and control["compiler_parent"] is None, "candidate lock")
        for index, slot in enumerate(g["trials"]):
            trial = runs[slot]
            require(
                trial["id"] == slot
                and trial["role"] == PHASES[index]
                and not trial["wrapper"]
                and trial["compiler_parent"] is None
                and all(
                    trial[k] == control[k]
                    for k in (
                        "items",
                        "client",
                        "target",
                        "local",
                        "requested",
                        "resolved",
                        "revision",
                    )
                ),
                "different trial request",
            )
            require(
                trial["status"] == ("pass" if index == 1 else control["status"]), "patch outcome"
            )
            if trial["status"] == "fail":
                require(
                    errors(trial) & errors(control),
                    "different failure in the original or reversed source",
                )
    return union


def caller(comparison, run):
    family = comparison["family"]
    (item,) = run["items"]
    body = family["queries"][item]["body"]
    manifest = (
        '[workspace]\n[package]\nname="branchline_subject"\nversion="0.0.0"\nedition="2021"\npublish=false\n'
        '[lib]\npath="src/lib.rs"\n[dependencies]\napi={path="../api",package='
        + json.dumps(family["plan"]["package"])
        + ",default-features="
        + json.dumps(family["plan"]["default_features"])
        + ",features="
        + json.dumps(run["requested"])
        + "}\n[features]\n"
    )
    for name in family["plan"]["features"]:
        manifest += json.dumps(name) + "=[]\n"
    target = run["target"]
    if target == "host":
        (target,) = [
            line.split(": ", 1)[1]
            for line in comparison["toolchain"]["rustc"].splitlines()
            if line.startswith("host: ")
        ]
    return dict(
        manifest=manifest,
        caller=f"pub fn __bl_q{item}() {{\n{body}\n}}\n",
        actual_target=target,
        local=run["local"],
    )


def combined(root, d, comparison, basis, chosen, compile_projects):
    patch = root / "combined.patch"
    if not (d.get("combined") or {}).get("file"):
        require(not patch.exists(), "unverified output on disk")
        return
    gate = check_record(d, comparison, chosen)
    diff = patch.read_bytes()
    require(diff == gate["diff"].encode(), "combined patch changed")
    old, new = snapshot(root / "inputs/before"), snapshot(root / "inputs/after")
    corrected = selection(old, new, basis, set(range(len(basis))) - chosen, True)
    with tempfile.TemporaryDirectory(prefix="independent preflight ") as folder:
        tmp = Path(folder).resolve()
        api = tmp / "api"
        restore(api, new)
        for phase, expected in enumerate([new, corrected, new]):
            if phase:
                git(api, diff, phase == 2)
            require(snapshot(api) == expected, "incorrect composed bytes")
            if compile_projects:
                for g in gate["goals"]:
                    run = copy.deepcopy(gate["runs"][g["trials"][phase]])
                    profile = caller(comparison, run)
                    for issue in run["diagnostics"]:
                        if issue["query"] in run["items"]:
                            issue["query"] = 0
                    check(profile, g["lock"], tmp, run)
            require(snapshot(api) == expected, "compilation changed source")
    print(
        "Verified the union of",
        len(chosen),
        "edits for",
        len(gate["goals"]),
        "protected caller configurations",
        flush=True,
    )


def verify(root, compile_projects=False):
    root = Path(root).resolve()
    d = read(root / "preflight.json")
    require(
        d["schema"] == "branchline-preflight/1"
        and d["seed"] == read(root / "seed.json")
        and d["discovery"] == read(root / "discovery/discovery.json"),
        "different inputs",
    )
    if not d["comparisons"]:
        require(
            d["exit"] == 3
            and not d["checks"]
            and not d["traces"]
            and not d["regressions"]
            and not (root / "combined.patch").exists(),
            "missing callers reported as conclusive",
        )
        return d
    comparison = read(root / "check/report.json")
    subprocess.run(
        [sys.executable, "-B", ROOT / "evaluation/verify.py", root / "check"],
        check=True,
        timeout=900,
    )
    row_data(d, comparison)
    basis, chosen = inspect_traces(root, d, comparison, compile_projects)
    combined(root, d, comparison, basis, chosen, compile_projects)
    require((d["exit"] == 1) == (d["regressions"] > 0 and d["exit"] != 4), "invalid exit status")
    if d["exit"] == 0:
        require(
            comparison["exit"] == 0
            and not d["discovery"]["partial"]
            and not d["unresolved"]
            and any(c["retained"] for c in d["comparisons"]),
            "unsupported clear verdict",
        )
    return d


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument(
        "--replay", action="store_true", help="also compile trusted projects, patches and reversals"
    )
    args = parser.parse_args()
    record = verify(args.report, args.replay)
    print("Verified preflight", record["package"], "status", record["exit"])
