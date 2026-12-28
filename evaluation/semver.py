#!/usr/bin/env python3
"""Run upstream API lints separately. These are not downstream build counts."""

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def document(plan, rev, stage, env):
    root = stage / rev["id"]
    root.mkdir()
    source = (HERE / "seeds" / rev["path"]).resolve()
    target = root / "target"
    target.mkdir()
    (root / "Cargo.toml").write_text(
        '[workspace]\n[package]\nname="bl_doc"\nversion="0.0.0"\n'
        'edition="2021"\n[lib]\npath="lib.rs"\n[dependencies]\n'
        "api={path=" + json.dumps(str(source)) + ",package=" + json.dumps(plan["package"]) + "}\n"
    )
    (root / "lib.rs").write_text("")
    subprocess.run(
        [
            "cargo",
            "rustdoc",
            "--offline",
            "--target-dir",
            target,
            "-p",
            plan["package"],
            "--lib",
            "--",
            "-Z",
            "unstable-options",
            "--output-format",
            "json",
            "--cap-lints",
            "allow",
        ],
        cwd=root,
        env=env,
        check=True,
    )
    (doc,) = list((target / "doc").glob("*.json"))
    return doc


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    args = p.parse_args()
    if args.output.exists():
        p.error("choose a new output")
    rows = []
    version = subprocess.check_output(["cargo", "semver-checks", "--version"], text=True).strip()
    for name in ("arrayvec", "bytes", "once_cell", "semver", "itoa", "base64", "ryu"):
        print(name, flush=True)
        plan = json.loads((HERE / "seeds" / (name + ".json")).read_text())
        with tempfile.TemporaryDirectory(prefix="branchline-semver-") as d:
            tmp = Path(d).resolve()
            env = dict(
                os.environ,
                CARGO_TERM_COLOR="never",
                CARGO_NET_OFFLINE="true",
                RUSTC_WORKSPACE_WRAPPER="",
                RUSTC_WRAPPER="",
                CARGO_ENCODED_RUSTFLAGS="",
            )
            before, after = [document(plan, r, tmp, env) for r in plan["revisions"]]
            home = tmp / "home"
            (home / "Library" / "Caches").mkdir(parents=True)
            env["CARGO_HOME"] = str(
                Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
            )
            if "RUSTUP_HOME" not in env:
                env["RUSTUP_HOME"] = str(Path.home() / ".rustup")
            env.update(HOME=str(home), XDG_CACHE_HOME=str(home))
            proc = subprocess.run(
                [
                    "cargo",
                    "semver-checks",
                    "--baseline-rustdoc",
                    before,
                    "--current-rustdoc",
                    after,
                    "--release-type",
                    "minor",
                ],
                env=env,
                capture_output=True,
                text=True,
                cwd=tmp,
            )
            output = proc.stderr + "\n" + proc.stdout
            if "checks:" not in output or "Summary" not in output:
                raise RuntimeError(output[:1000])
            summary = [
                re.sub(r"\[ +[0-9.]+s\] ", "", line.strip())
                for line in output.splitlines()
                if any(
                    x in line for x in ("checks:", "Summary", "FAIL", "PASS", "WARN", "Checking ")
                )
            ]
            row = dict(
                crate=name,
                versions=[x["id"] for x in plan["revisions"]],
                exit=proc.returncode,
                summary=summary,
            )
            rows.append(row)
            print(row, flush=True)
    with args.output.open("x") as f:
        json.dump(
            dict(tool=version, release_type="minor", dependency_features="default", rows=rows),
            f,
            indent=2,
        )
        f.write("\n")


if __name__ == "__main__":
    main()
