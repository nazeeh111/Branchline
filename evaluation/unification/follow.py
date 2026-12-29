#!/usr/bin/env python3
"""Check every break and incomplete pair again using explicitly separated target units."""

import argparse
import json
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path

from build import container, pair, parse
from confirm import analyze, plan
from registry import IMAGE, notice
from resolve import HERE, HOST, identity, require, write
from survey import SHARDS
from survey_build import cases, decision

STATES = dict(json.loads((HERE / "comparisons.json").read_text())["states"])


def explicit(base, row, phase, version):
    proc = subprocess.run(
        [
            *container(base, phase),
            IMAGE,
            "cargo",
            "check",
            "--target",
            HOST,
            "--lib",
            "--message-format=json",
            "--locked",
            "--offline",
        ],
        capture_output=True,
        text=True,
        timeout=900,
    )
    lines = []
    skipped = 0
    # Cargo may separately compile the same version for a build script. Require
    # the library file to live in the explicit target tree before comparing it.
    for raw in proc.stdout.splitlines():
        event = json.loads(raw)
        if event["reason"] == "compiler-artifact" and "lib" in event["target"]["kind"]:
            if not any(p.startswith(f"/tmp/target/{HOST}/") for p in event["filenames"]):
                skipped += 1
                continue
        lines.append(raw)
    proc.stdout = "\n".join(lines)
    data = parse(proc, row, phase, version)
    data["excluded_host_libraries"] = skipped
    return data


def inspect(item, base, cache, binary, output):
    n, row, d, locks, lost = item
    version = pair(base, row, d, locks, cache)
    observations = {p: explicit(base, row, p, version) for p in ("before", "after")}
    state = decision(row, d, observations)
    data = dict(index=n, initial=STATES[n], target=state, results=observations)
    write(output / "target.json", data)
    if state == "unknown":
        for side, x in observations.items():
            if x["verdict"] == "unknown":
                print("Unavailable", n, side, json.dumps([x["upstream"][:6], x["detail"][-160:]]))
    if state != "candidate":
        return [n, state]
    family = plan(row)
    family["targets"] = [HOST]
    for key in ("client", "before", "after"):
        package = base / "source" / identity(row[key])
        manifest = tomllib.loads((package / "Cargo.toml").read_text())
        history = package / ".cargo_vcs_info.json"
        notice(
            "Crate",
            [
                n,
                key,
                identity(row[key]),
                manifest["package"].get("repository"),
                json.loads(history.read_text()).get("git", {}).get("sha1")
                if history.is_file()
                else None,
            ],
        )
    folder = analyze(n, base, binary, output, family)
    report = json.loads((folder / "report.json").read_text())
    (comparison,) = report["comparisons"]
    require(
        comparison["regressed"]["count"] == 1 and report["exit"] == 1, "CLI missed a stock failure"
    )
    (witness,) = comparison["witnesses"]
    diag = witness["diagnostic"]
    require(
        any(
            (m["code"], Path(m["file"]).name, m["line"], m["column"], m["message"])
            == (diag["code"], diag["file"], diag["line"], diag["column"], diag["message"])
            for m in observations["after"]["diagnostics"]
        ),
        "different client failure",
    )
    fix = witness.get("feature_repair", {}).get("request")
    notice(
        "Follow",
        [n, identity(row["client"]), diag["code"], diag["message"][:165], row["shared"], lost, fix],
    )
    for r in report["runs"]:
        if r["role"] not in ("feature-check", "feature-withdraw", "replay"):
            continue
        shared = [
            pkg
            for pkg in (r.get("project_features") or {}).get("normal", [])
            if pkg["package"] == row["shared"]
        ]
        print(
            "Request",
            n,
            r["role"],
            r["revision"],
            r["status"],
            json.dumps(shared),
            json.dumps(str(r.get("detail", ""))[:220]),
        )
    return [n, "confirmed", fix]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("resolution", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--shard", required=True, type=int, choices=range(SHARDS))
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    require(
        subprocess.check_output(["cargo", "-V"], text=True).startswith("cargo 1.94.0 "),
        "expected Cargo 1.94.0",
    )
    args.output.mkdir(parents=True)
    result = []
    with tempfile.TemporaryDirectory(prefix="bl-repeat-") as c:
        for item in cases(args.resolution, args.shard):
            n = item[0]
            if STATES[n] not in ("unknown", "incomplete", "candidate"):
                continue
            dest = args.output / f"{n:03d}"
            dest.mkdir()
            with tempfile.TemporaryDirectory(prefix="bl-explicit-") as t:
                result.append(inspect(item, Path(t).resolve(), Path(c), args.binary, dest))
    write(args.output / "summary.json", dict(image=IMAGE, cases=result))
    notice("Retest", result)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notice("Incomplete", str(exc)[:840])
        raise
