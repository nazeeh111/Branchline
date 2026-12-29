#!/usr/bin/env python3
"""Build and replay an offline demonstration from repository-owned sources."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))
from verify import validate  # noqa: E402


def demo(cli, driver, dest):
    version = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
    name = f"branchline-{version}-demo"
    dest.mkdir(exist_ok=True, parents=True)
    path = dest / (name + ".zip")
    with tempfile.TemporaryDirectory(prefix="branchline-demo-") as tmp:
        base = Path(tmp).resolve()
        stage = base / "build" / name
        stage.mkdir(parents=True)
        files = subprocess.check_output(
            [
                "git",
                "ls-files",
                "--",
                "examples/pulse",
                "examples/dial",
                "LICENSE-MIT",
                "LICENSE-APACHE",
                "src/web/OFL.txt",
            ],
            cwd=ROOT,
            text=True,
        )
        for item in files.splitlines():
            target = stage / item
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / item, target)
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True)
        (stage / "commit.txt").write_text(revision)
        subprocess.run([cli, "reproduce", "--html", stage / "cases.html"], check=True, cwd=stage)
        code = subprocess.run(
            [cli, "check", "examples/pulse/plan.json", "--audit", "--attribute", "--out", "report"],
            cwd=stage,
        ).returncode
        if code != 1:
            raise ValueError(f"expected the demo to catch a regression, received exit {code}")
        subprocess.run(
            [
                cli,
                "trace",
                ROOT / "evaluation/results/dependencies",
                "2",
                "296",
                "--html",
                stage / "queries.html",
            ],
            check=True,
            cwd=stage,
        )
        (stage / "history.json").write_bytes(
            subprocess.check_output([cli, "history", "report", "--json"], cwd=stage)
        )
        (stage / "frontier.json").write_bytes(
            subprocess.check_output([cli, "frontier", "report", "--json"], cwd=stage)
        )
        selection = json.loads(
            subprocess.check_output(
                [cli, "suite", "report", "--plans", "selected", "--json"], cwd=stage
            )
        )
        if not selection["minimum_proven"] or selection["tests"][0]["features"] != [
            "compact",
            "metrics",
        ]:
            raise ValueError("incorrect distinguishing test")
        env = dict(os.environ, RUSTUP_TOOLCHAIN="nightly-2026-03-05", CARGO_NET_OFFLINE="true")
        subprocess.run(
            [
                cli,
                "check",
                "examples/pulse/observed.json",
                "--family-cache",
                "--audit",
                "--driver",
                driver,
                "--observe-types",
                "--trace-queries",
                "--out",
                "typed",
            ],
            cwd=stage,
            env=env,
            check=True,
        )
        (stage / "typed/values.json").write_bytes(
            subprocess.check_output([cli, "values", "typed", "--json"], cwd=stage)
        )
        subprocess.run(
            [cli, "trace", "typed", "0", "--html", "typed/queries.html"], cwd=stage, check=True
        )
        repaired = subprocess.run(
            [cli, "check", "examples/dial/plan.json", "--attribute", "--repair", "--out", "dial"],
            cwd=stage,
        )
        if repaired.returncode != 1 or not (stage / "dial/witnesses/0000/repair.patch").is_file():
            raise ValueError("missing tested downstream patch")
        (stage / "START.md").write_text("""# Branchline offline demonstration

Open [the report](report/report.html) in a browser. Everything it displays is inside the file.
Select a square to change the requested build. Compare the same build across candidates.
The recorder loses three supported configurations when the channel slot type narrows.

Open [the Cargo cases](cases.html) to inspect 46 projects. The commands there
expect the separate cases archive, or a case exported by the installed CLI.

Open [the compiler graph](queries.html) to inspect a saved, instrumented Pulse run.
Select a type check and follow its incoming or outgoing edges. Run 2, node 296
shows a disk load used by eight assignments for each of two clients. The ordinary
report above and the instrumented example came from separate builds.
[The smallest distinguishing test](selected/suite.json) enables `compact` and `metrics`.
The [exported plan](selected/case-0000.json) checks that one assignment across all revisions.
[History](history.json) records adjacent changes in the given revision order.
[Candidate comparison](frontier.json) compares both proposals to the same baseline.

## What changes when every original build passes?

Open [the second compiler graph](typed/queries.html). The unannotated slot call
has two observed type-check fingerprints. In four of its 24 requests, the method
returns `u8`. The other 20 use `u16`. All 36 client builds pass. The
[second report](typed/report.html) links to generated projects that explicitly
ask for the old type and fail on the narrowed result. The [recorded values](typed/values.json)
are scoped to this compiler. They do not certify equal runtime behavior.

## Repair a different break

The [display report](dial/report.html) has one broken feature combination. The optional
[patch](dial/witnesses/0000/repair.patch) explicitly calls the display trait.
It passed a build with each release. Check its context here without editing any files.

```sh
git apply --check --no-index --directory=examples/dial/display dial/witnesses/0000/repair.patch
```

## Reproduce the first break

You only need an installed Rust toolchain. The archived lockfiles were tested on Rust 1.94.0.
Open a terminal in this extracted directory. The first command succeeds. The second
must report E0308, a mismatched type.

```sh
cd report
cargo check --manifest-path witnesses/0000/before/Cargo.toml --offline --locked --lib --no-default-features --features compact,metrics
cargo check --manifest-path witnesses/0000/after/Cargo.toml --offline --locked --lib --no-default-features --features compact,metrics
```

The report contains [the exact guard](report/report.json) and the
[statement-minimal witness](report/witnesses/0000/README.md). Keep the directory structure intact.
[The repository](https://github.com/nazeeh111/Branchline) includes the source, independent
verifier, historical experiments and installation instructions.
""")
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(stage.rglob("*")):
                if not file.is_file():
                    continue
                data = file.read_bytes()
                if any(
                    marker in data
                    for marker in (bytes(str(base), "utf-8"), b"/Users/", b"/home/runner/")
                ):
                    raise ValueError("nonportable path in demo")
                archive.write(file, file.relative_to(stage.parent))
        extracted = base / "relocated example"
        with zipfile.ZipFile(path) as archive:
            if archive.testzip() is not None:
                raise ValueError("corrupt demo")
            archive.extractall(extracted)
        evidence = validate(extracted / name / "report", [], True, edits=True)
        if (evidence["comparisons"]["regressed"], evidence["audits"]) != (3, 120):
            raise ValueError("incorrect demo evidence")
        patched = validate(extracted / name / "dial", [], True, edits=True)
        if patched["comparisons"] != {"regressed": 1, "retained": 1}:
            raise ValueError("incorrect repair demo")
        typed = validate(extracted / name / "typed", [], True)
        if typed["builds"] != {"passed": 36} or typed["audits"] != 36:
            raise ValueError("incorrect query result demo")
        code = subprocess.run(
            [cli, "check", "selected/case-0000.json", "--direct", "--out", "recheck"],
            cwd=extracted / name,
        ).returncode
        if code != 1 or validate(extracted / name / "recheck", [], False)["comparisons"] != {
            "regressed": 1,
            "retained": 1,
        }:
            raise ValueError("relocated plan did not isolate the distinguishing build")
        print(path, evidence, patched, typed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/branchline")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--driver", type=Path, default=ROOT / "target/portable/bin/branchline-driver"
    )
    args = parser.parse_args()
    demo(args.binary.resolve(), args.driver.resolve(), args.out.resolve())
