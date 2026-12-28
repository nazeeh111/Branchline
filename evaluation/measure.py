#!/usr/bin/env python3
"""Measure one end-to-end run, including setup, diagnosis and paired replays."""

import argparse
import hashlib
import json
import os
import platform
import resource
import subprocess
import time
from pathlib import Path


def main():
    p = argparse.ArgumentParser()
    p.add_argument("binary", type=Path)
    p.add_argument("plan", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--incremental", action=argparse.BooleanOptionalAction, default=True)
    args = p.parse_args()
    if args.output.exists():
        p.error("choose a new output directory")
    env = dict(
        os.environ,
        CARGO_INCREMENTAL=str(int(args.incremental)),
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_NET_OFFLINE="true",
        CARGO_ENCODED_RUSTFLAGS="",
    )
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    proc = subprocess.run(
        [args.binary.resolve(), "check", args.plan, "--out", args.output], env=env
    )
    wall = time.monotonic() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"Branchline exit status {proc.returncode}")
    filename = args.output / "report.json"
    report = json.loads(filename.read_text())
    if report["counts"]["unresolved_comparisons"] or report["exit"] != proc.returncode:
        raise RuntimeError("incomplete evidence")
    data = dict(
        cpu_seconds=cpu,
        wall_seconds=wall,
        incremental=args.incremental,
        host=platform.system() + "-" + platform.machine(),
        plan_sha256=hashlib.sha256(args.plan.read_bytes()).hexdigest(),
        binary_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        report_sha256=hashlib.sha256(filename.read_bytes()).hexdigest(),
    )
    (args.output / "timing.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"{cpu:.3f} child CPU seconds, {wall:.3f} wall seconds")


if __name__ == "__main__":
    main()
