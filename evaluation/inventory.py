#!/usr/bin/env python3
"""Rebuild the prost-types study as a single metadata-derived Cargo family."""

import argparse
import json
import subprocess
from pathlib import Path

from fetch import HERE, tree
from history import PACKAGES, prefetch
from verify import require, validate

VERSIONS = ["0.11.6", "0.11.7", "0.11.8"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--binary", type=Path, required=True)
    args = p.parse_args()
    binary = args.binary.resolve(strict=True)
    inventory = args.out / "generated"
    report = args.out / "comparison"
    inputs = [HERE / "corpus" / ("prost-types-" + v) for v in VERSIONS]
    for name in PACKAGES:
        plan = json.loads((HERE / "plans" / (name + ".json")).read_text())
        client = plan["consumers"][0]["project"]
        inputs.append((HERE / "plans" / client["path"]).resolve())
        prefetch(plan)
    before = [tree(p) for p in inputs]
    args.out.mkdir(exist_ok=False, parents=True)
    commands = [binary, "init", "--out", inventory, "--features", "derive,serde,text-format"]
    for flag, path in zip(
        ["--baseline", "--candidate", "--candidate", "--downstream", "--downstream"],
        inputs,
        strict=True,
    ):
        commands.extend([flag, path])
    subprocess.run(commands, check=True)
    generated = json.loads((inventory / "plan.json").read_text())
    listed = json.loads((inventory / "inventory.json").read_text())
    require(listed["libraries"] == 2 and len(listed["packages"]) == 2, "incorrect client inventory")
    require(
        [v["id"] for v in generated["revisions"]] == ["v" + v for v in VERSIONS],
        "incorrect checkout ordering",
    )
    require(
        all(c["normal_edges"] and not c["skipped"] for c in listed["packages"]),
        "not a direct dependency",
    )
    proc = subprocess.run([binary, "check", inventory / "plan.json", "--out", report])
    data = json.loads((report / "report.json").read_text())
    print((report / "summary.md").read_text()[:1800])
    require(
        proc.returncode == data["exit"] == 1 and data["counts"]["direct"] == 27,
        "expected 27 selected whole-library builds",
    )
    require(data["counts"]["unresolved_comparisons"] == 0, "incomplete joined analysis")
    checked = validate(report, [], True)
    require(checked["comparisons"] == dict(regressed=9, retained=9), "unexpected comparison")
    rows = []
    for row in data["comparisons"]:
        package = next(
            c["project"]["package"] for c in generated["consumers"] if c["id"] == row["client"]
        )
        expected = {"prost-reflect": 8, "protoc-gen-prost": 1}[package]
        result = "regressed" if row["candidate"] == "v0.11.7" else "retained"
        require(
            row["support"]["count"] == row[result]["count"] == expected, "wrong per-client policy"
        )
        if result == "regressed":
            require(
                row["witnesses"]
                and all(w["diagnostic"]["code"] == "E0603" for w in row["witnesses"]),
                "different regression",
            )
        rows.append(
            dict(client=row["client"], candidate=row["candidate"], outcome=result, count=expected)
        )
    require(before == [tree(p) for p in inputs], "inventory or check modified a source")
    result = dict(plan=generated, rows=rows, independent=checked)
    (args.out / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print("INVENTORY_RESULT", json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
