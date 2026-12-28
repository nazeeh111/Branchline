#!/usr/bin/env python3
"""Check the user examples using only registry packages and stock Cargo."""

import argparse
import json
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(folder, args, target):
    env = dict(
        os.environ,
        CARGO_TARGET_DIR=str(target),
        CARGO_INCREMENTAL="0",
        CARGO_TERM_COLOR="never",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
    )
    return subprocess.run(
        ["cargo", *args], cwd=folder, env=env, capture_output=True, text=True, timeout=420
    )


def check(folder, lib, mode, opts, failure, target):
    config = tomllib.loads((folder / "Cargo.toml").read_text())
    dep = config["dependencies"]["wire" if lib == "serde_bytes" else lib]
    version = (dep["version"] if isinstance(dep, dict) else dep).removeprefix("=")
    require(
        (folder / config["lib"]["path"]).resolve() == folder.parent / "lib.rs", "unexpected source"
    )
    status = command(folder, ["check", "--frozen", "--lib", "--message-format=json", *opts], target)
    log = [json.loads(line) for line in status.stdout.splitlines()]
    errors = []
    client_warnings = []
    expected_crate = lib if lib == "serde_bytes" else "branchline_tinystr_lookup"
    for event in log:
        if event["reason"] != "compiler-message":
            continue
        m = event["message"]
        if m["level"] == "error":
            require(event["target"]["name"] == expected_crate, "unexpected error origin")
            errors.append((m.get("code") or {}).get("code"))
        if m["level"] == "warning" and event["target"]["name"].startswith("branchline_"):
            client_warnings.append(m["message"])
    require(not client_warnings, f"warnings in consumer: {client_warnings}")
    if failure:
        require(
            status.returncode == 101 and failure in errors,
            f"{folder}: expected {failure}, got {errors} {status.stderr[-550:]}",
        )
    else:
        require(
            status.returncode == 0
            and not errors
            and any(
                e["reason"] == "compiler-artifact"
                and Path(e["manifest_path"]).resolve() == folder / "Cargo.toml"
                for e in log
            ),
            status.stderr[-650:],
        )
        if lib == "tinystr":
            test = command(folder, ["test", "--frozen", "--lib", *opts], target)
            require(
                test.returncode == 0 and "1 passed" in test.stdout,
                test.stdout[-500:] + test.stderr[-500:],
            )
    require(
        any(
            f"{lib}@{version}" in e.get("package_id", "") and "registry+" in e["package_id"]
            for e in log
        ),
        "wrong registry input",
    )
    print(
        "REGISTRY",
        lib,
        version,
        mode,
        "pass" if not errors else f"{expected_crate} {failure}",
        flush=True,
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--offline", action="store_true")
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="bl-real-clients-") as tmp:
        target = Path(tmp).resolve()
        for lib, case in [("tinystr", "tinystr-lookup"), ("serde_bytes", "serde-edge")]:
            for side in ("before", "after") if lib == "tinystr" else ("before", "after", "fixed"):
                folder = EXAMPLES / case / side
                if not args.offline:
                    fetch = command(folder, ["fetch", "--locked"], target)
                    require(fetch.returncode == 0, f"{folder} {fetch.stderr[-700:]}")
                if lib == "tinystr":
                    modes = [
                        ("inferred", [], "E0277" if side == "after" else None),
                        ("annotated", ["--features", "explicit_types"], None),
                    ]
                else:
                    err = "E0407" if side == "after" else None
                    modes = [
                        ("std", [], err),
                        ("alloc", ["--no-default-features", "--features", "alloc"], err),
                        ("bare", ["--no-default-features"], None),
                        ("unified", ["--features", "companion"], None),
                    ]
                for label, flags, code in modes:
                    check(folder, lib, label, flags, code, target / lib / side / label)


if __name__ == "__main__":
    main()
