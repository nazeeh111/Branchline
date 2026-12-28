#!/usr/bin/env python3
"""Exhaustive direct rustc comparator for the restricted scalar-feature plans.

Cargo builds dependency metadata once per requested upstream context. Each
complete cfg-selected client is then checked by its own ordinary rustc process.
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
from replay import require


def run(plan_path):
    plan = json.loads(plan_path.read_text())
    names = plan["features"]
    require(len(names) <= 12, "too many direct rustc invocations")
    groups = defaultdict(list)
    for mask in range(1 << len(names)):
        local = enabled(names, mask)
        key = tuple(sorted(k for k, v in plan.get("forward", {}).items() if v in local))
        groups[key].append(mask)
    cpu_time = elapsed = 0.0
    records = {}
    with tempfile.TemporaryDirectory(prefix="branchline-rustc-control-") as temp:
        scratch = Path(temp).resolve()
        target = scratch / "target"
        env = dict(
            os.environ,
            CARGO_TARGET_DIR=str(target),
            CARGO_NET_OFFLINE="true",
            CARGO_INCREMENTAL="0",
            RUSTC_WRAPPER="",
            RUSTC_WORKSPACE_WRAPPER="",
            CARGO_ENCODED_RUSTFLAGS="",
            CARGO_TERM_COLOR="never",
        )
        for key in (
            "RUSTFLAGS",
            "CARGO_BUILD_TARGET",
            "CARGO_BUILD_BUILD_DIR",
            "BRANCHLINE_COMPILER_REQUEST",
        ):
            env.pop(key, None)

        def timed(command, folder):
            nonlocal cpu_time, elapsed
            start = time.monotonic()
            pre = cpu()
            proc = subprocess.run(command, cwd=folder, capture_output=True, env=env, timeout=600)
            cpu_time += cpu() - pre
            elapsed += time.monotonic() - start
            require(
                b"internal compiler error" not in proc.stderr and b"signal:" not in proc.stderr,
                "compiler process crashed",
            )
            return proc

        for rev in plan["revisions"]:
            root = scratch / rev["id"]
            api = build_project(plan, plan_path.parent, rev, root)
            # Retain the independent Cargo control's exact source as the input
            # to every call. Only the dependency preparation root is empty.
            lib = root / "src/lib.rs"
            client = root / "downstream.rs"
            lib.rename(client)
            lib.touch()
            rows = []
            for features, masks in groups.items():
                activate = [plan["forward"][n] for n in features]
                cmd = [
                    "cargo",
                    "check",
                    "--lib",
                    "--offline",
                    "--message-format=json",
                    "--no-default-features",
                ]
                if activate:
                    cmd.extend(["--features", ",".join(activate)])
                proc = timed(cmd, root)
                require(proc.returncode == 0, f"metadata preparation failed {proc.stderr[-600:]!r}")
                events = [json.loads(s) for s in proc.stdout.splitlines()]
                (artifact,) = [
                    e
                    for e in events
                    if e["reason"] == "compiler-artifact"
                    and Path(e["manifest_path"]).parent.resolve() == api
                    and e["target"]["kind"] == ["lib"]
                ]
                resolved = sorted(artifact["features"])
                require(
                    [n for n in resolved if n in plan.get("forward", {})] == list(features),
                    "unexpected upstream features for direct rustc",
                )
                (meta,) = [Path(p) for p in artifact["filenames"] if p.endswith(".rmeta")]
                require(meta.is_relative_to(target) and meta.stat().st_size > 0, "missing metadata")
                for mask in masks:
                    folder = root / f"out-{mask}"
                    folder.mkdir()
                    command = [
                        "rustc",
                        "--crate-name",
                        "branchline_subject",
                        "--edition=2021",
                        "--crate-type=lib",
                        "--emit=metadata",
                        "--error-format=json",
                        "--extern",
                        f"api={meta}",
                        "-L",
                        f"dependency={meta.parent}",
                        "--out-dir",
                        folder,
                        "downstream.rs",
                    ]
                    for flag in enabled(names, mask):
                        command.extend(["--cfg", "feature=" + json.dumps(flag)])
                    proc = timed(command, root)
                    codes = []
                    for line in proc.stderr.splitlines():
                        msg = json.loads(line)
                        if msg["level"] == "error" and msg.get("code"):
                            require(
                                any(
                                    s["is_primary"] and s["file_name"] == "downstream.rs"
                                    for s in msg["spans"]
                                ),
                                "nonclient diagnostic",
                            )
                            codes.append(msg["code"]["code"])
                    ok = proc.returncode == 0
                    require(
                        (ok and not codes and (folder / "libbranchline_subject.rmeta").is_file())
                        or (proc.returncode == 1 and codes),
                        f"invalid rustc outcome for {mask}: {proc.stderr[-800:]!r}",
                    )
                    rows.append(dict(mask=mask, success=ok, codes=codes, resolved=resolved))
            records[rev["id"]] = sorted(rows, key=lambda r: r["mask"])
    return dict(
        mode="rustc",
        strategy="rmeta-v1",
        incremental=False,
        cpu_seconds=cpu_time,
        wall_seconds=elapsed,
        plan_sha256=hashlib.sha256(plan_path.read_bytes()).hexdigest(),
        host=platform.system() + "-" + platform.machine(),
        features=names,
        revisions=records,
        **{
            tool: subprocess.check_output(tool.split(), text=True).strip()
            for tool in ("rustc -Vv", "cargo -V")
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    require(not args.output.exists(), "choose a fresh path")
    result = run(args.plan.resolve())
    with args.output.open("x") as file:
        file.write(json.dumps(result, separators=(",", ":")) + "\n")
