#!/usr/bin/env python3
"""Replay the prost-types visibility regression on two intact published dependents."""

import argparse
import json
import subprocess
import tempfile
import tomllib
from pathlib import Path

from verify import require, validate

HERE = Path(__file__).resolve().parent
PACKAGES = ["protoc-gen-prost", "prost-reflect"]


def prefetch(plan):
    """Fill Cargo's download cache once. Keep changes out of every package."""
    client = plan["consumers"][0]["project"]
    path = (HERE / "plans" / client["path"]).resolve()
    with tempfile.TemporaryDirectory(prefix="branchline-history-") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "src/lib.rs").touch()
        (root / "Cargo.toml").write_text(
            '[workspace]\n[package]\nname="seed"\nversion="0.0.0"\nedition="2021"\n'
            "[dependencies]\nclient = { package = "
            + json.dumps(client["package"])
            + ", path = "
            + json.dumps(str(path))
            + ", features = "
            + json.dumps(plan["features"])
            + " }\n"
        )
        subprocess.run(["cargo", "fetch"], cwd=root, check=True)


def registry(lock):
    return sorted(
        (p["name"], p["version"], p.get("checksum"))
        for p in tomllib.loads(lock.read_text())["package"]
        if "source" in p
    )


def verify(path, package, replay):
    report = json.loads((path / "report.json").read_text())
    plan = json.loads((HERE / "plans" / (package + ".json")).read_text())
    count = 1 << len(plan["features"])
    require(report["exit"] == 1, "expected confirmed regression")
    require(report["counts"]["direct"] == count * 3, "expected full direct checks")
    require(report["counts"]["unresolved_comparisons"] == 0, "incomplete downstream experiment")
    require(report["family"]["plan"]["features"] == plan["features"], "feature list drift")
    bad, fixed = report["comparisons"]
    require(
        bad["candidate"] == "v0.11.7" and bad["regressed"]["count"] == count,
        "expected regression for all supported clients on 0.11.7",
    )
    require(
        fixed["candidate"] == "v0.11.8" and fixed["retained"]["count"] == count,
        "the fixed release should pass every build",
    )
    for r in report["runs"]:
        if r["role"] in ("direct", "replay"):
            edge = r["dependency_edge"]
            require(
                edge.startswith(package + " ")
                and edge.endswith("(prost-types " + r["revision"][1:] + ")"),
                "incorrect Cargo dependency edge",
            )
    for w in bad["witnesses"]:
        require(w["diagnostic"]["code"] == "E0603", "wrong compiler diagnostic")
        require(
            w.get("slice") and w["slice"]["call"] == "use prost_types::compiler",
            "a one-statement reduction was not reproduced",
        )
        require(
            any(
                c["verified"]
                and c.get("scope") == "project"
                and c["edit"] == "restore mod compiler"
                for c in w["causes"]
            ),
            "expected a verified intervention on compiler visibility",
        )
        root = path / w["path"]
        require(
            registry(root / "before/Cargo.lock") == registry(root / "after/Cargo.lock"),
            "registry resolution changed in the paired reproducer",
        )
    checked = validate(path, [], replay, edits=replay)
    print(package, checked, flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--binary", type=Path, help="generate a fresh result before verification")
    p.add_argument(
        "--replay",
        action="store_true",
        help="run ordinary offline Cargo on each trusted witness and reconstruct its verified edits",
    )
    args = p.parse_args()
    if args.binary:
        args.out.mkdir(parents=True, exist_ok=False)
    for package in PACKAGES:
        plan_path = HERE / "plans" / (package + ".json")
        result = args.out / package
        if args.binary:
            plan = json.loads(plan_path.read_text())
            prefetch(plan)
            proc = subprocess.run(
                [args.binary.resolve(), "check", plan_path, "--attribute", "--out", result]
            )
            if not (result / "report.json").is_file():
                raise RuntimeError(f"no completed {package} report, exit {proc.returncode}")
            print((result / "summary.md").read_text()[:3000], flush=True)
            report = json.loads((result / "report.json").read_text())
            print(
                "First witness", str(report["comparisons"][0]["witnesses"][:1])[:1400], flush=True
            )
            require(proc.returncode == report["exit"], "different process and report exits")
        verify(result, package, args.replay)


if __name__ == "__main__":
    main()
