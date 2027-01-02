"""Exercise a trusted host client with stock Cargo and one executable per recorded build."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from dispatch_verify import verify
from project_evidence import manifest
from sources import git, restore, snapshot
from verify import require


def execute(part, root, report, row, patch, program):
    plan = report["plan"]
    requested = plan["consumers"][row["client"]]["project"]
    run = report["runs"][row["stock"]]
    require(run["target"] == "host" and row["methods"] is not None, "requires observed host builds")
    client = part / "downstream"
    api = part / "api"
    original = snapshot(root / requested["path"])
    library = snapshot(root / plan["revisions"][row["release"]]["path"])
    restore(api, library)
    restore(client, original)
    if row["phase"] != "original":
        git(client, patch)
        if row["phase"] == "reversed":
            git(client, patch, True)
    before = snapshot(client)
    require((before != original) == (row["phase"] == "patched"), "wrong client variant")
    harness = part / "harness"
    (harness / "src").mkdir(parents=True)
    (harness / "src/main.rs").write_bytes(program)
    (harness / "Cargo.toml").write_text(manifest(requested, run, plan["package"]))
    pin = harness / "Cargo.lock"
    pin.write_text(row["lock"])
    command = ["cargo", "run", "--offline", "--locked", "--no-default-features", "--quiet"]
    if run["local"]:
        command += ["--features", ",".join(run["local"])]
    with tempfile.TemporaryDirectory(dir=part) as target:
        env = dict(
            os.environ,
            CARGO_TARGET_DIR=target,
            CARGO_BUILD_BUILD_DIR=target,
            CARGO_ENCODED_RUSTFLAGS="",
            RUSTC_WRAPPER="",
            RUSTC_WORKSPACE_WRAPPER="",
        )
        for k in ("CARGO_RESOLVER_LOCKFILE_PATH", "RUSTFLAGS", "CARGO_BUILD_TARGET"):
            env.pop(k, None)
        args = [
            command[0],
            "--config",
            "resolver.lockfile-path=" + json.dumps(str(pin)),
            *command[1:],
            "--message-format=json",
        ]
        proc = subprocess.run(args, cwd=harness, env=env, capture_output=True, timeout=600)
        (part / "build.log").write_bytes(proc.stderr)
        require(proc.returncode == 0, proc.stderr[-750:].decode(errors="replace"))
        lines = iter(proc.stdout.splitlines(keepends=True))
        events = []
        for line in lines:
            event = json.loads(line)
            events.append(event)
            if event["reason"] == "build-finished":
                break
        require(events and events[-1].get("success"), "missing Cargo completion")
        for directory in (client, api):
            (unit,) = [
                e
                for e in events
                if e["reason"] == "compiler-artifact"
                and e["target"]["kind"][0] in ("lib", "rlib")
                and e["manifest_path"] == str(directory / "Cargo.toml")
            ]
            require(not unit["fresh"], "reused library")
            expected = (
                report["runs"][row["traced"]]["project_unit"]["features"]
                if directory == client
                else run["resolved"]
            )
            require(sorted(unit["features"]) == sorted(expected), "runtime feature drift")
        (binary,) = [
            e["executable"]
            for e in events
            if e.get("executable") and e.get("manifest_path") == str(harness / "Cargo.toml")
        ]
        stdout = b"".join(lines)
        repeat = subprocess.run(
            [binary], cwd=harness, env=env, capture_output=True, timeout=120, check=True
        )
        require(stdout == repeat.stdout, "observed nondeterministic stdout")
    require(
        pin.read_text() == row["lock"] and snapshot(client) == before and snapshot(api) == library,
        "runtime inputs changed",
    )
    if row["phase"] == "patched":
        git(client, patch, True)
        require(snapshot(client) == original, "client reversal failed")
        git(client, patch)
        require(snapshot(client) == before, "client reapplication failed")
    (part / "stdout").write_bytes(stdout)
    (part / "command.json").write_text(json.dumps(command) + "\n")
    return stdout


def run(root, report, index, program, out):
    out.mkdir(parents=True)
    records = []
    patch = next((p for p in report["patches"] if p["package"] == index and p["file"]), None)
    variants = patch["trials"] if patch else []
    rows = [row for row in report["cells"] if row["package"] == index]
    require(rows, "missing client")
    outputs = {}
    for row in rows + variants:
        part = out / f"case-{len(records):03d}"
        key = (row["client"], row["release"], row["phase"])
        content = execute(
            part, root, report, row, patch["diff"].encode() if patch else b"", program
        )
        outputs[key] = content
        base = outputs[(key[0], 0, "original")]
        if key[-1] == "reversed":
            require(content == outputs[(*key[:2], "original")], "reversal did not restore stdout")
        record = dict(
            client=key[0],
            release=key[1],
            phase=key[2],
            folder=part.name,
            same_as_baseline=content == base,
        )
        print(record, flush=True)
        records.append(record)
    (out / "runtime.json").write_text(json.dumps(records, indent=2) + "\n")
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Execute a trusted Rust main against every observed version and edit."
    )
    parser.add_argument("report", type=Path)
    parser.add_argument("--main", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--package", type=int, default=0)
    options = parser.parse_args()
    root = options.report.resolve()
    data = json.loads((root / "dispatch.json").read_text())
    verify(root, data)
    run(root, data, options.package, options.main.read_bytes(), options.out.resolve())
