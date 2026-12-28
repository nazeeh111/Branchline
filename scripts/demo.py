#!/usr/bin/env python3
"""Build and replay an offline demonstration from repository-owned sources."""

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))
from verify import validate  # noqa: E402


def demo(cli, dest):
    name = "branchline-0.1.0-demo"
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
        (stage / "frontier.json").write_bytes(
            subprocess.check_output([cli, "frontier", "report", "--json"], cwd=stage)
        )
        (stage / "START.md").write_text("""# Branchline offline demonstration

Open [the report](report/report.html) in a browser. Everything it displays is inside the file.
Select a square to change the requested build. Compare the same build across candidates.
The recorder loses three supported configurations when the channel slot type narrows.

## Reproduce the break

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
        print(path, evidence)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/branchline")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    demo(args.binary.resolve(), args.out.resolve())
