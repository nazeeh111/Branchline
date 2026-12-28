#!/usr/bin/env python3
"""Regenerate the discovery study from release-only seeds with pinned compilers."""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from history import prefetch
from verify import require, validate

HERE = Path(__file__).resolve().parent
NIGHTLY = "nightly-2026-09-01"
LEGACY = "1.79.0"
DIAGNOSTICS = {
    "arrayvec": ["E0282"],
    "bytes": ["E0790", "E0790"],
    "once_cell": ["E0308"],
    "semver": ["E0061"],
    "itoa": ["E0382", "E0432", "E0432"],
    "base64": [],
    "ryu": [],
}


def command(*args, expect):
    result = subprocess.run(args)
    require(
        result.returncode == expect, f"{args[1:3]} returned {result.returncode}, expected {expect}"
    )


def generated(binary, root, name):
    directory = root / name
    opts = ["--shadow"] if name == "semver" else []
    if binary:
        command(
            binary,
            "discover",
            HERE / "seeds" / (name + ".json"),
            "--out",
            directory,
            *opts,
            expect=3 if name == "ryu" else 0,
        )
    discovery = json.loads((directory / "discovery.json").read_text())
    require(
        not discovery["partial"] and discovery["unvisited_assignments"] == 0,
        f"{name}: some discovery contexts could not be visited",
    )
    if name == "ryu":
        require(discovery["probes"] == 0, "unexpected ryu hypothesis")
        return
    plan = directory / "plan.json"
    out = directory / "check"
    if binary:
        command(
            binary,
            "check",
            plan,
            "--out",
            out,
            "--audit",
            "--attribute",
            expect=3 if name == "base64" else 1,
        )
    result = validate(out, [], bool(binary), edits=bool(binary))
    data = json.loads((out / "report.json").read_text())
    witnesses = [w for c in data["comparisons"] for w in c["witnesses"]]
    require(
        Counter(w["diagnostic"]["code"] for w in witnesses) == Counter(DIAGNOSTICS[name]),
        f"{name}: compiler diagnostics changed",
    )
    require(
        data["counts"]["unresolved_comparisons"] == int(name == "base64"),
        f"{name}: unresolved count changed",
    )
    require(
        not data["study"]["disagreements"] and not data["study"]["skipped_audits"], "audit failure"
    )
    if name in ("arrayvec", "bytes", "once_cell"):
        for w in witnesses:
            require(
                w["statement_minimal"] and any(c["verified"] for c in w["causes"]),
                "unverified additive change",
            )
    print(name, result, flush=True)
    if name == "base64":
        legacy = directory / "legacy"
        if binary:
            os.environ["RUSTUP_TOOLCHAIN"] = LEGACY
            try:
                command(binary, "check", plan, "--out", legacy, "--direct", expect=1)
                validate(legacy, [], True)
            finally:
                os.environ["RUSTUP_TOOLCHAIN"] = NIGHTLY
        legacy_report = json.loads((legacy / "report.json").read_text())
        require(
            legacy_report["comparisons"][0]["witnesses"][0]["diagnostic"]["code"] == "E0308",
            "expected the older compiler to reproduce a variant type change",
        )
        validate(legacy, [], False)


def projects(binary, root):
    for name, counts in [("unchanged", (8, 0)), ("migration", (8, 2)), ("feature-union", (16, 0))]:
        plan = HERE / "plans" / (name + ".json")
        out = root / name
        if binary:
            doc = json.loads(plan.read_text())
            for client in doc["consumers"]:
                prefetch(dict(doc, consumers=[client]))
            extra = ["--share-features", "--audit"] if name == "feature-union" else []
            command(binary, "check", plan, "--out", out, *extra, expect=int(counts[1] > 0))
        checked = validate(out, [], bool(binary))
        data = json.loads((out / "report.json").read_text())["counts"]
        require(
            (data["classified"], data["regressions"]) == counts and data["unknown_builds"] == 0,
            "project verdict drift",
        )
        if name == "feature-union":
            require(
                data["direct"] == data["audit_checks"] == 8,
                "expected eight independently audited aliases",
            )
        print(name, checked, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--binary", type=Path, help="regenerate before verifying, requires rustup")
    args = parser.parse_args()
    binary = args.binary.resolve() if args.binary else None
    if binary:
        os.environ["RUSTUP_TOOLCHAIN"] = NIGHTLY
        args.out.mkdir(parents=True, exist_ok=False)
        versions = {}
        for tool in (NIGHTLY, LEGACY):
            versions[tool] = subprocess.check_output(
                ["rustup", "run", tool, "rustc", "-vV"], text=True
            )
        (args.out / "toolchains.json").write_text(json.dumps(versions, indent=2) + "\n")
    for name in DIAGNOSTICS:
        generated(binary, args.out, name)
    projects(binary, args.out)
    if binary:
        subprocess.run(
            [sys.executable, HERE / "semver.py", args.out / "api-lints.json"], check=True
        )
    api = json.loads((args.out / "api-lints.json").read_text())
    require(
        api["tool"] == "cargo-semver-checks 0.52.0"
        and {r["crate"]: r["exit"] for r in api["rows"]}
        == {k: 100 if k in ("base64", "itoa") else 0 for k in DIAGNOSTICS},
        "upstream lint results changed",
    )
