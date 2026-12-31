#!/usr/bin/env python3
"""Trace archived compiler witnesses against all changed source files of four tag pairs."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from sources import verify as verify_sources
from verify import ROOT, replay, require, validate

sys.path.insert(0, str(ROOT / "evaluation"))
from fetch import materialize

CASES = {
    "once_cell": ("1.20.2", "1.21.0", ["--hunks"]),
    "itoa": ("0.4.8", "1.0.1", []),
    "bytes": ("1.4.0", "1.5.0", ["--hunks"]),
    "arrayvec": ("0.7.4", "0.7.6", ["--split", "src/array_string.rs"]),
}


def study(args, name):
    old, new, parts = CASES[name]
    root = args.out.resolve()
    work = root / "sources"
    inputs = []
    for version in (old, new):
        pins = json.loads((ROOT / "evaluation/corpus.lock.json").read_text())
        (record,) = [p for p in pins if p["package"] == name and p["version"] == version]
        materialize(record, args.cache, directory=work)
        inputs.append(work / f"{name}-{version}")
    witness = ROOT / "evaluation/findings" / name / "check/witnesses/0000"
    out = root / name
    if args.binary:
        cmd = [
            args.binary,
            "isolate",
            *inputs,
            "--witness",
            witness,
            "--source-only",
            "--audit",
            "--patch",
            "--budget",
            "2048",
            *parts,
            "--out",
            out,
        ]
        if args.driver:
            cmd += ["--driver", args.driver]
        proc = subprocess.run(cmd, timeout=8400, capture_output=True, text=True)
        print(name, proc.returncode, (proc.stderr + proc.stdout)[:1750], flush=True)
        require(proc.returncode in (1, 3), f"unexpected result for {name}")
    d = validate(json.loads((out / "report.json").read_text()))
    (profile,) = d["profiles"]
    require(profile["ordinary_complete"] and not profile["disagreement"], "not fully audited")
    replay(out, d)
    verify_sources(out, *inputs, True)
    result = dict(
        package=name,
        release=[old, new],
        mode=d["source_mode"],
        diagnostic=d["witness"]["diagnostic"]["code"],
        edits=len(d["edits"]),
        selections=d["selections"],
        pass_count=profile["passed"],
        fail_count=profile["failed"],
        unknown=profile["unresolved"],
        minimal_failures=len(profile["minimal_failures"]),
        minimal_rollbacks=len(profile["minimal_rollbacks"]),
        switches=len(profile["switches"] or []),
        verified_pairs=sum(a["confirmed"] for a in d["projects"]),
        verified_patches=sum(bool(a["file"]) for a in d["patches"]),
        checks=len(d["runs"]),
    )
    print("::notice title=Historical source isolation::" + json.dumps(result), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--driver", type=Path)
    parser.add_argument("--case", action="append", choices=CASES)
    args = parser.parse_args()
    results = [study(args, name) for name in (args.case or CASES)]
    print("verified", sum(int(r["selections"]) for r in results), "ordinary selections")
