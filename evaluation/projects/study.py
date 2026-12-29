#!/usr/bin/env python3
"""Time or independently verify the real-project trials. Run from a trusted checkout."""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import control
from check import ARMS, inspect, order, read
from inputs import CASES, HERE, digest, plan_for, prepare, require, source_hashes, write


def version(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


def collect(args, work, root):
    case = CASES[args.case]
    sources = prepare(work, case, args.cache, args.vendor)
    root.mkdir()
    write(root / "plan.json", plan_for(case))
    paths = [control.project(work, case, i) for i, _ in enumerate(case["versions"])]
    mapping = control.observe(work, case, paths)
    write(root / "graph.json", mapping)
    metadata = dict(
        case=args.case,
        quick=args.quick,
        vendor_smoke=args.vendor is not None,
        graph=digest(root / "graph.json"),
        cases=digest(HERE / "cases.json"),
        packages=digest(HERE / "packages.json"),
        sources=sources,
        binary=digest(args.binary),
        hack=version("cargo", "hack", "--version"),
        toolchain={exe: version(exe, "-Vv") for exe in ("rustc", "cargo")},
    )
    write(root / "metadata.json", metadata)
    for i in range(1 if args.quick else len(ARMS)):
        dest = root / f"trial-{i}"
        dest.mkdir()
        arms = {}
        for arm in order(i):
            print(args.case, i, arm, flush=True)
            target = work / f"target-{arm}-{i}"
            target.mkdir()
            if arm == "branchline":
                out = dest / "analysis"
                p, t = control.invoke(
                    root,
                    [args.binary, "check", "plan.json", "--share-features", "--out", out],
                    target,
                    (0, 1),
                )
                arms[arm] = dict(report=digest(out / "report.json"), exit=p.returncode, **t)
            else:
                arms[arm] = control.measure(arm, target, paths, case, mapping)
        write(dest / "measurements.json", dict(order=order(i), arms=arms))
    summary = inspect(
        root, args.case, quick=args.quick, local=args.vendor is not None, execute=True
    )
    require(sources == source_hashes(work), "source bytes changed during trial")
    write(root / "summary.json", summary)
    return summary


def run(args):
    if not args.binary:
        result = inspect(args.root, args.case, quick=args.quick, local=args.vendor is not None)
        require(result == read(args.root / "summary.json"), "summary disagrees with saved controls")
        if not args.replay:
            return result
    with tempfile.TemporaryDirectory(prefix="branchline-whole-") as tmp:
        work = Path(tmp).resolve()
        root = work / "study"
        if args.binary:
            require(not args.root.exists(), "choose a fresh result directory")
            args.binary = args.binary.resolve(strict=True)
            summary = collect(args, work, root)
            shutil.copytree(root, args.root)
            return summary
        # Restore the original relative path topology in a private directory.
        sources = prepare(work, CASES[args.case], args.cache, args.vendor)
        require(
            sources == read(args.root / "metadata.json")["sources"],
            "source bytes differ from collection",
        )
        shutil.copytree(args.root, root)
        require(
            result
            == inspect(
                root, args.case, quick=args.quick, local=args.vendor is not None, execute=True
            ),
            "independent witness replay changed the certificate",
        )
        require(sources == source_hashes(work), "sources mutated during replay")
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", choices=CASES)
    p.add_argument("root", type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--binary", type=Path, help="collect fresh measurements with this binary")
    mode.add_argument(
        "--replay", action="store_true", help="also rebuild trusted witnesses with ordinary Cargo"
    )
    p.add_argument("--quick", action="store_true", help="one rotation, all requests")
    p.add_argument("--cache", type=Path, help="cache upstream archives by package and version")
    p.add_argument(
        "--vendor", type=Path, help="local smoke only, pre-vendored registry dependencies"
    )
    args = p.parse_args()
    if args.vendor and not args.quick:
        p.error("local vendor copies can only be used for a quick trial")
    result = run(args)
    data = {key: value for key, value in result.items() if key != "raw"}
    data["sha256"] = digest(args.root / "summary.json")
    print("::notice title=Verified project::" + json.dumps(data, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print(
            "::error title=Whole-project study::"
            + str(err).replace("%", "%25").replace("\r", " ").replace("\n", " ")[:1700]
        )
        raise
