#!/usr/bin/env python3
"""Build and replay an offline demonstration from repository-owned sources."""

import argparse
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


def demo(cli, dest):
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

Open [the compiler graph](queries.html) to inspect a saved, instrumented Pulse run.
Select a type check and follow its incoming or outgoing edges. Run 2, node 296
shows a disk load used by eight assignments for each of two clients. The ordinary
report above and the instrumented example came from separate builds.
[History](history.json) records adjacent changes in the given revision order.
[Candidate comparison](frontier.json) compares both proposals to the same baseline.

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
        print(path, evidence, patched)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/branchline")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    demo(args.binary.resolve(), args.out.resolve())
