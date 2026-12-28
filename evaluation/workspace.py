#!/usr/bin/env python3
"""Stronger control: one Cargo workspace per upstream projection.
Use --keep-going to check all independent library targets in that workspace.
Grouping avoids Cargo feature unification across distinct dependency demands.
"""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from oracle import build_project, cpu, enabled


def run(plan_path, jobs, incremental):
    plan = json.loads(plan_path.read_text())
    flags = plan["features"]
    if len(flags) > 12:
        raise ValueError("too many workspace members")
    groups = defaultdict(list)
    for mask in range(1 << len(flags)):
        local = enabled(flags, mask)
        groups[
            tuple(sorted(edge for edge, name in plan.get("forward", {}).items() if name in local))
        ].append(mask)
    data = {}
    total = wall = 0.0
    with tempfile.TemporaryDirectory(prefix="branchline-workspace-") as scratch:
        tmp = Path(scratch).resolve()
        target = tmp / "target"
        target.mkdir()
        env = dict(
            os.environ,
            CARGO_INCREMENTAL=str(int(incremental)),
            CARGO_TARGET_DIR=str(target),
            CARGO_NET_OFFLINE="true",
            CARGO_TERM_COLOR="never",
            RUSTC_WRAPPER="",
            RUSTC_WORKSPACE_WRAPPER="",
            CARGO_ENCODED_RUSTFLAGS="",
        )
        env.pop("CARGO_BUILD_TARGET", None)
        env.pop("CARGO_BUILD_BUILD_DIR", None)
        for rev in plan["revisions"]:
            rows = []
            for index, (features, masks) in enumerate(groups.items()):
                print(rev["id"], features, len(masks), flush=True)
                root = tmp / (rev["id"] + "-" + str(index))
                root.mkdir()
                members, requests = {}, []
                for mask in masks:
                    name = f"bl_{mask:05}"
                    members[name] = mask
                    dep = build_project(plan, plan_path.parent, rev, root / name)
                    manifest = root / name / "Cargo.toml"
                    text = (
                        manifest.read_text()
                        .replace("[workspace]\n", "")
                        .replace('name="branchline_subject"', "name=" + json.dumps(name))
                    )
                    manifest.write_text(text)
                    for flag in enabled(flags, mask):
                        requests.append(name + "/" + flag)
                (root / "Cargo.toml").write_text(
                    '[workspace]\nresolver="2"\nmembers=' + json.dumps(list(members)) + "\n"
                )
                command = [
                    "cargo",
                    "check",
                    "--lib",
                    "--workspace",
                    "--keep-going",
                    "--offline",
                    "--message-format=json",
                    "--no-default-features",
                    "--jobs",
                    str(jobs),
                ]
                if requests:
                    command += ["--features", ",".join(requests)]
                t = time.monotonic()
                pre = cpu()
                result = subprocess.run(command, cwd=root, capture_output=True, env=env)
                total += cpu() - pre
                wall += time.monotonic() - t
                if result.returncode not in (0, 101):
                    raise ValueError(result.stderr[-1024:])
                success, errors, resolved = set(), defaultdict(list), None
                for line in result.stdout.splitlines():
                    event = json.loads(line)
                    if "target" not in event:
                        continue
                    name = event["target"]["name"]
                    path = Path(event["manifest_path"]).parent.resolve()
                    if (
                        path == dep
                        and event["reason"] == "compiler-artifact"
                        and event["target"]["kind"][0] == "lib"
                    ):
                        resolved = sorted(event["features"])
                        continue
                    if name not in members or path != root / name:
                        continue
                    mask = members[name]
                    if event["reason"] == "compiler-artifact":
                        if sorted(event["features"]) != enabled(flags, mask):
                            raise ValueError("unexpected Cargo workspace feature selection")
                        success.add(mask)
                    elif event["reason"] == "compiler-message":
                        msg = event["message"]
                        if msg["level"] == "error" and msg.get("code"):
                            errors[mask].append(msg["code"]["code"])
                if resolved is None or sorted(set(resolved) & set(plan.get("forward", {}))) != list(
                    features
                ):
                    raise ValueError(
                        f"upstream feature drift: {resolved} vs {features}\n{result.stderr[-850:]}"
                    )
                if set(masks) != (success | errors.keys()) or success & errors.keys():
                    raise ValueError(
                        f"missing or conflicting Cargo artifacts\n{result.stderr[-1000:]}"
                    )
                if bool(errors) != bool(result.returncode):
                    raise ValueError("Cargo exit mismatch")
                rows += [
                    dict(mask=m, success=m in success, codes=errors[m], resolved=resolved)
                    for m in masks
                ]
                print("checked", len(rows), "cumulative CPU", round(total, 3), flush=True)
            data[rev["id"]] = sorted(rows, key=lambda row: row["mask"])
    result = dict(
        mode="workspace",
        jobs=jobs,
        incremental=incremental,
        cpu_seconds=total,
        wall_seconds=wall,
        plan_sha256=hashlib.sha256(plan_path.read_bytes()).hexdigest(),
        host=platform.system() + "-" + platform.machine(),
        features=flags,
        revisions=data,
    )
    for tool in ["rustc -Vv", "cargo -V"]:
        result[tool] = subprocess.check_output(tool.split(), text=True).strip()
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("plan", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--incremental", action=argparse.BooleanOptionalAction, default=False)
    args = p.parse_args()
    if args.output.exists():
        p.error("choose a new output file")
    result = run(args.plan.resolve(), args.jobs, args.incremental)
    with args.output.open("x") as dest:
        json.dump(result, dest, separators=(",", ":"))
        dest.write("\n")
