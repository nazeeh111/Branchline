#!/usr/bin/env python3
"""Run paired, fresh-target experiments. Never overwrite a partial run."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGES = ["arrayvec", "bytes", "once_cell-clean", "once_cell", "itoa"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--binary", type=Path)
    p.add_argument("--repetitions", type=int, default=3)
    p.add_argument("--first", type=int, default=1)
    p.add_argument(
        "--arms",
        nargs="+",
        choices=["workspace", "hack", "cargo", "branchline"],
        default=["hack", "workspace", "branchline"],
    )
    p.add_argument("--packages", choices=PACKAGES, nargs="+", default=PACKAGES)
    p.add_argument("--incremental", action=argparse.BooleanOptionalAction, default=False)
    args = p.parse_args()
    if "branchline" in args.arms and not args.binary:
        p.error("--binary required")
    if args.repetitions < 1 or args.first < 1:
        p.error("positive repetitions and first required")
    args.out.mkdir(parents=True, exist_ok=True)
    incr = "--incremental" if args.incremental else "--no-incremental"
    for k in range(args.first, args.first + args.repetitions):
        packages = args.packages if k % 2 else list(reversed(args.packages))
        for pi, name in enumerate(packages):
            plan = HERE / "plans" / (name + ".json")
            offset = (pi + k) % len(args.arms)
            for arm in args.arms[offset:] + args.arms[:offset]:
                key = f"{name}-{arm}-{k}"
                dest = args.out / key
                if arm == "branchline":
                    command = [HERE / "measure.py", args.binary, plan, dest, incr]
                else:
                    dest = dest.with_suffix(".json")
                    command = (
                        [HERE / "workspace.py", plan, dest, incr]
                        if arm == "workspace"
                        else [HERE / "oracle.py", plan, dest, "--mode", arm, incr]
                    )
                if dest.exists():
                    raise FileExistsError(f"{dest}: use a fresh run path or --first")
                print(key, flush=True)
                subprocess.run([sys.executable, *command], check=True)
            if "branchline" in args.arms:
                branch = args.out / f"{name}-branchline-{k}"
                controls = [
                    args.out / f"{name}-{a}-{k}.json" for a in args.arms if a != "branchline"
                ]
                proc = subprocess.run(
                    [sys.executable, HERE / "verify.py", branch, *controls],
                    check=True,
                    stdout=subprocess.PIPE,
                    text=True,
                )
                print(json.loads(proc.stdout), flush=True)


if __name__ == "__main__":
    main()
