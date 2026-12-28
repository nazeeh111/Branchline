#!/usr/bin/env python3
"""Independent Cargo consumer generator and cargo-hack or direct Cargo oracle.

Intentionally accepts a smaller language than Branchline. No implementation
code or precomputed Branchline result is used to derive any verdict.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import resource
import shlex
import subprocess
import tempfile
import time
from pathlib import Path


def cpu():
    s = resource.getrusage(resource.RUSAGE_CHILDREN)
    return s.ru_utime + s.ru_stime


def build_project(plan, base, rev, root):
    if (
        plan.get("consumers")
        or plan.get("support", "true") != "true"
        or plan.get("targets", ["host"]) != ["host"]
    ):
        raise ValueError("the powerset control requires one unconstrained host consumer")
    root.mkdir()
    (root / "src").mkdir()
    source = []
    for i, probe in enumerate(plan["probes"]):
        flag = probe.get("when", "true")
        if flag != "true":
            if flag not in plan["features"]:
                raise ValueError("the control only translates single-feature guards")
            source.append(f"#[cfg(feature = {json.dumps(flag)})]")
        source.append("pub fn __bl_q" + str(i) + "() {\n" + probe["body"] + "\n}")
    (root / "src/lib.rs").write_text("\n".join(source) + "\n")
    dep = (base / rev["path"]).resolve()
    manifest = [
        "[workspace]",
        "[package]",
        'name="branchline_subject"',
        'version="0.0.0"',
        'edition="2021"',
        "[dependencies]",
        "api={package="
        + json.dumps(plan["package"])
        + ", path="
        + json.dumps(str(dep))
        + ", default-features="
        + json.dumps(plan.get("default_features", True))
        + "}",
        "[features]",
    ]
    for dst in plan.get("forward", {}).values():
        if dst not in plan["features"]:
            raise ValueError("control needs direct feature forwarding")
    for flag in plan["features"]:
        edges = ["api/" + dep for dep, local in plan.get("forward", {}).items() if local == flag]
        manifest.append(f"{json.dumps(flag)}={json.dumps(edges)}")
    (root / "Cargo.toml").write_text("\n".join(manifest) + "\n")
    return dep


def parse_stream(raw, root, dep):
    rows = []
    codes = []
    features = None
    upstream = None
    for line in raw.splitlines():
        if not line.startswith(b"{"):
            raise ValueError(f"unrecognized Cargo event: {line[:200]}")
        obj = json.loads(line)
        reason = obj["reason"]
        if reason == "build-finished":
            if upstream is None or obj["success"] != (features is not None and not codes):
                raise ValueError("incomplete or contradictory Cargo evidence")
            if not obj["success"] and not codes:
                raise ValueError("failure was not a downstream compiler diagnostic")
            rows.append((obj["success"], features, upstream, codes))
            features, upstream, codes = None, None, []
        elif obj.get("manifest_path"):
            path = Path(obj["manifest_path"]).parent.resolve()
            if reason == "compiler-artifact" and obj["target"]["kind"][0] == "lib":
                if path == dep:
                    upstream = sorted(obj["features"])
                if path == root:
                    features = sorted(obj["features"])
            if reason == "compiler-message" and path == root:
                msg = obj["message"]
                if msg["level"] == "error" and msg.get("code"):
                    codes.append(msg["code"]["code"])
    return rows


def enabled(flags, mask):
    return sorted(f for i, f in enumerate(flags) if mask & (1 << i))


def run(plan_path, work, mode, incremental, limit):
    plan = json.loads(plan_path.read_text())
    flags = plan["features"]
    if len(flags) > 14:
        raise ValueError("too many exhaustive control cases")
    count = 1 << len(flags)
    env = dict(
        os.environ,
        CARGO_INCREMENTAL=str(int(incremental)),
        CARGO_NET_OFFLINE="true",
        CARGO_TERM_COLOR="never",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
    )
    env.pop("CARGO_BUILD_TARGET", None)
    env.pop("CARGO_BUILD_BUILD_DIR", None)
    target = work / "target"
    target.mkdir(exist_ok=True)
    env["CARGO_TARGET_DIR"] = str(target)
    data = {}
    total_cpu = total_wall = 0
    for index, rev in enumerate(plan["revisions"]):
        root = work / rev["id"]
        dep = build_project(plan, plan_path.parent, rev, root)
        print("start", rev["id"], count, "builds", flush=True)
        if limit:
            masks = [0, count - 1, 1, 2, 3][:limit]
        else:
            masks = list(range(count))
        rows = []
        schedule = []
        cmd = ["cargo", "check", "--lib", "--offline", "--message-format=json"]
        start = time.monotonic()
        before = cpu()
        if mode == "hack":
            if limit:
                raise ValueError("use --mode cargo to run a smoke subset")
            cmd = ["cargo", "hack", *cmd[1:], "--feature-powerset", "--keep-going"]
            result = subprocess.run(cmd, cwd=root, env=env, capture_output=True)
            after = cpu()
            wall = time.monotonic() - start
            if result.returncode not in (0, 1, 101):
                raise ValueError(result.stderr[-1000:])
            (work / f"{index}.stderr").write_bytes(result.stderr)
            (work / f"{index}.jsonl").write_bytes(result.stdout)
            for line in result.stderr.decode().splitlines():
                match = re.search(r"running `(.*?)` on branchline_subject \((\d+)/(\d+)\)", line)
                if match:
                    invocation = shlex.split(match[1])
                    if (
                        "--no-default-features" not in invocation
                        or int(match[2]) != len(schedule) + 1
                    ):
                        raise ValueError(line)
                    names = (
                        invocation[invocation.index("--features") + 1].split(",")
                        if "--features" in invocation
                        else []
                    )
                    schedule.append(sum(1 << flags.index(f) for f in names))
            rows = parse_stream(result.stdout, root, dep)
            if result.returncode == 0 and any(not row[0] for row in rows):
                raise ValueError("cargo-hack swallowed a failure")
        else:
            used_cpu = used_wall = 0
            for mask in masks:
                names = enabled(flags, mask)
                command = [*cmd, "--no-default-features"]
                if names:
                    command += ["--features", ",".join(names)]
                pre = cpu()
                tic = time.monotonic()
                result = subprocess.run(command, cwd=root, env=env, capture_output=True)
                used_wall += time.monotonic() - tic
                used_cpu += cpu() - pre
                if result.returncode not in (0, 101):
                    raise ValueError(result.stderr[-1000:])
                (row,) = parse_stream(result.stdout, root, dep)
                schedule.append(mask)
                rows.append(row)
            after = before + used_cpu
            wall = used_wall
        if sorted(schedule) != sorted(masks) or len(rows) != len(schedule):
            raise ValueError(
                f"expected {len(masks)} complete builds, got {len(schedule)} invocations and {len(rows)} results"
            )
        items = {}
        for mask, (ok, features, actual, codes) in zip(schedule, rows):
            local = enabled(flags, mask)
            if ok and features != local:
                raise ValueError(f"feature mismatch: {features!r} vs {local!r}")
            for upstream, flag in plan.get("forward", {}).items():
                if (upstream in actual) != (flag in local):
                    raise ValueError(f"unexpected upstream feature closure {actual!r}")
            items[mask] = dict(success=ok, codes=codes, resolved=actual)
        data[rev["id"]] = [dict(mask=k, **items[k]) for k in sorted(items)]
        print(
            "completed",
            rev["id"],
            "failures",
            sum(not row[0] for row in rows),
            "child CPU seconds",
            round(after - before, 3),
            flush=True,
        )
        total_cpu += after - before
        total_wall += wall
    result = dict(
        mode=mode,
        incremental=incremental,
        cpu_seconds=total_cpu,
        wall_seconds=total_wall,
        plan_sha256=hashlib.sha256(plan_path.read_bytes()).hexdigest(),
        host=platform.system() + "-" + platform.machine(),
        features=flags,
        revisions=data,
    )
    for tool in ["rustc -Vv", "cargo -V"] + (["cargo hack --version"] if mode == "hack" else []):
        result[tool] = subprocess.check_output(tool.split(), text=True).strip()
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("plan", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--mode", choices=["hack", "cargo"], default="hack")
    p.add_argument("--incremental", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--limit", type=int)
    args = p.parse_args()
    if args.output.exists():
        p.error("choose a new output file")
    with tempfile.TemporaryDirectory(prefix="branchline-control-") as temp:
        work = Path(temp).resolve()
        result = run(args.plan.resolve(), work, args.mode, args.incremental, args.limit)
    with args.output.open("x") as out:
        json.dump(result, out, separators=(",", ":"))
        out.write("\n")


if __name__ == "__main__":
    main()
