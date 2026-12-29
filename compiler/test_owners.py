#!/usr/bin/env python3
"""Check the Rust function index against the original records and each Cargo mask."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation"))
from project_owners import check, functions
from query_values import masks, region
from replay import require
from verify import validate


def read(p):
    return json.loads(p.read_text())


def run(binary, folder, *extra):
    return json.loads(subprocess.check_output([binary, "owners", folder, *extra, "--json"]))


def verify(folder, table):
    validate(folder, [], False)
    report = read(folder / "report.json")
    stats = check(folder, report)
    plan = report["family"]["plan"]
    require(
        len(plan["features"]) <= 12 and len(plan["consumers"]) == 1 and len(plan["targets"]) == 1,
        "expected one bounded client in this independent check",
    )
    require(
        table["schema"] == "branchline-owners/1"
        and table["revisions"] == [r["id"] for r in plan["revisions"]]
        and table["features"] == plan["features"]
        and table["clients"] == [plan["consumers"][0]["id"]]
        and table["targets"] == plan["targets"]
        and table["audit_checks"] == report["counts"]["audit_checks"]
        and table["toolchain"] == report["toolchain"]
        and table["family_cache"] == report["mode"]["family_cache"],
        "different compiler, revision or feature policy",
    )
    require(
        set(table["summary"])
        == set(
            (
                "functions",
                "computed",
                "loaded",
                "paired",
                "feature_loads",
                "revision_loads",
                "unpaired",
                "green_recomputed",
                "borrowck_computed",
                "expanded",
                "other_bodies",
                "truncated",
            )
        )
        and all(n == stats.get(k, 0) for k, n in table["summary"].items()),
        "incorrect compiler totals",
    )
    family = dict(features=plan["features"], decision_nodes=report["family"]["decision_nodes"])
    unit_domains = {}
    assignments = set()
    for w in report["study"]["worlds"]:
        ri = w["revision"]
        assignments.update((ri, m) for m in masks(family, w["support"]))
        for fact in w["facts"]:
            if fact["run"] is not None:
                unit_domains.setdefault(fact["run"], set()).update(
                    (ri, m) for m in masks(family, fact["guard"])
                )
    raw = {}
    previous = {}
    last = None
    for r in report["runs"]:
        if r["role"] != "direct":
            continue
        i = r["id"]
        unit = table["units"][str(i)]
        require(
            unit["client"] == unit["target"] == 0
            and unit["status"] == r["status"]
            and unit["api"] == r["resolved"]
            and unit["local"] == r["local"]
            and {(ri, m) for ri in unit["revisions"] for m in region(table, unit["guard"])}
            == unit_domains[i],
            "guard or request drifted",
        )
        if r["status"] != "unknown":
            require(
                unit["features"] == r["project_unit"]["features"]
                and unit["lane"] == r["project_unit"]["lane"],
                "wrong effective build",
            )
        if r["status"] != "pass":
            last = None
            continue
        data, _ = functions(folder / "project-owners" / f"{i}.tsv")
        for key, record in data.items():
            raw[i, key] = record
            if record["loaded"] and (last, key) in raw:
                previous[i, key] = last
        last = i
    require({str(k) for k in unit_domains} == set(table["units"]), "different unit inventory")
    keys = set()
    for group in table["functions"]:
        key = group["key"]
        require(
            key not in keys and group["client"] == group["target"] == 0 and group["reads"],
            "unbound key",
        )
        keys.add(key)
        covered = set()
        for receipt in group["reads"]:
            entry = receipt["run"], key
            require(
                entry in raw
                and receipt == dict(run=entry[0], previous=previous.get(entry), **raw.pop(entry)),
                "incorrect function identity, result, or predecessor",
            )
            covered.update(unit_domains[entry[0]])
        negative = set()
        for absent in group["unobserved"]:
            members = {
                (i, m) for i in absent["revisions"] for m in region(table, absent["condition"])
            }
            require(not negative.intersection(members), "duplicate absent assignment")
            negative.update(members)
        require(
            negative == assignments - covered and covered <= assignments, "unearned owner coverage"
        )
    require(not raw, "unreported observed function")
    print(
        "Confirmed", len(keys), "compiler keys and the exact complements of their observed guards."
    )


def exercise(binary, root):
    table = run(binary, root)
    verify(root, table)
    first = table["functions"][0]
    for value in (first["key"], first["reads"][0]["name"]):
        match = run(binary, root, value)
        require(
            first in match["functions"]
            and all(
                g["key"] == value or all(obs["name"] == value for obs in g["reads"])
                for g in match["functions"]
            ),
            "function filter changed the results",
        )
    # Exercise rejection using temporary copies. No changes to saved tables.
    with tempfile.TemporaryDirectory(prefix="bl-owners-test-") as td:
        dest = Path(td)
        shutil.copytree(root / "project-owners", dest / "project-owners")
        source = (root / "report.json").read_bytes()
        run_id = first["reads"][0]["run"]
        path = dest / "project-owners" / f"{run_id}.tsv"
        original = path.read_bytes()
        for case in (
            "summary",
            "row",
            "mode",
            "partition",
            "mask",
            "feature",
            "receipt",
            "duplicate",
            "audit",
        ):
            data = json.loads(source)
            r = data["runs"][run_id]
            unit = r["project_unit"]
            path.write_bytes(original)
            if case == "summary":
                unit["summary"]["computed"] += 1
            if case == "row":
                path.write_bytes(original[:-4])
            if case == "mode":
                data["mode"]["trace_projects"] = False
            if case == "partition":
                unit["lane"] += 100
            if case == "mask":
                r["local"] = ["nonexistent"]
            if case == "feature":
                unit["features"] = ["nonexistent"]
            if case == "receipt":
                r["wrapper"] = False
            if case == "audit":
                data["study"]["disagreements"] = 1
            if case == "duplicate":
                path.write_bytes(original + original)
            (dest / "report.json").write_text(json.dumps(data))
            p = subprocess.run([binary, "owners", dest, "--json"], capture_output=True)
            require(p.returncode == 2, f"did not reject {case} mutation")
    print(
        "Rejected corrupted owner records, guards, compiler units, cache lanes and withdrawn evidence."
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("root", type=Path)
    args = p.parse_args()
    exercise(args.binary, args.root)
