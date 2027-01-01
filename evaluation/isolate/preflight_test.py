#!/usr/bin/env python3
"""Run the integrated command in a Git package and check a conflicting rollback."""

import argparse
import json
import subprocess
from pathlib import Path

from sources import snapshot
from verify import require

from preflight import verify


def create(root, new):
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text(
        '[workspace]\n[package]\nname="telemetry"\nversion="1.0.0"\nedition="2021"\n[features]\ncompact=[]\n'
    )
    (root / "src/lib.rs").write_text(
        ("pub fn channel() -> u16 {7}\n" if new else "pub fn channel() -> u8 {4}\n")
        + '#[cfg(feature="compact")]\n'
        + ("pub fn width() -> u64 {5}\n" if new else "pub fn width() -> u32 {3}\n")
        + ("pub fn untouched() -> u8 {9}\n" if new else "pub fn untouched() -> u8 {1}\n")
    )


def run(args, name, paths, flags, exit_code):
    root = args.out / name
    proc = subprocess.run(
        [args.binary, "preflight", *paths, *flags, "--out", root],
        capture_output=True,
        text=True,
        timeout=5400,
    )
    print(name, proc.returncode, proc.stdout[-660:], proc.stderr[:420], flush=True)
    require(proc.returncode == exit_code, f"unexpected preflight code for {name}")
    rec = json.loads((root / "preflight.json").read_text())
    require(rec["exit"] == exit_code, "status mismatch")
    copy = root.with_suffix(".html")
    subprocess.run([args.binary, "render", root, "--out", copy], check=True, timeout=120)
    require(copy.read_bytes() == (root / "index.html").read_bytes(), "offline rendering drift")
    require(verify(root) == rec, "independent preflight check")
    return rec


def git(folder, *words):
    return subprocess.check_output(["git", *words], cwd=folder)


def main(args):
    root = args.out / "source tree" / "library"
    args.out.mkdir(parents=True)
    create(root, False)
    git(root, "init", "-q", str(root.parent))
    git(root, "add", "src", "Cargo.toml")
    git(
        root,
        "-c",
        "user.name=Branchline",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "baseline",
    )
    original = snapshot(root)
    create(root, True)
    state = snapshot(root)
    status = git(root, "status", "--porcelain=v1", "-z")
    calls = [
        "--caller",
        "let _: u8 = api::channel();",
        "--caller",
        '#[cfg(feature="compact")] let _: u32 = api::width();',
        "--caller",
        "let _: u8 = api::untouched();",
        "--vary",
        "compact",
    ]
    good = run(args, "together", [root, "--from", "HEAD"], calls, 1)
    require(good["revision"] == git(root, "rev-parse", "HEAD").decode().strip(), "wrong Git source")
    require(snapshot(args.out / "together/inputs/before") == original, "incorrect baseline")
    require(
        good["regressions"] == 3 and good["unresolved"] == 0 and len(good["comparisons"]) == 6,
        "expected three failures across six requests",
    )
    patch = good["combined"]
    require(
        patch.get("file") == "combined.patch"
        and len(patch["edits"]) == 2
        and len(patch["runs"]) == 18
        and "untouched"
        not in "".join(line for line in patch["diff"].splitlines() if line.startswith(("-", "+"))),
        f"no complete two-declaration intervention. {patch.get('reason')}",
    )
    print("Rechecked both edits across six caller configurations", flush=True)
    # The release changes the signature on purpose. A newly working
    # caller requires u16, so the combined rollback must be rejected.
    two = ["--caller", "let _: u8 = api::channel();", "--caller", "let _: u16 = api::channel();"]
    bad = run(args, "conflict", [root], two, 1)
    require(
        bad["regressions"] == 1
        and bad["combined"]["reason"]
        and not bad["combined"]["file"]
        and any(row["repaired"] == 1 for row in bad["comparisons"])
        and not (args.out / "conflict/combined.patch").exists()
        and len(bad["combined"]["runs"]) == 6,
        "a collateral failure escaped the release gate",
    )
    print("Withheld the rollback that breaks a newly passing caller", flush=True)
    gap = run(args, "cutoff", [root], ["--max-checks", "1", *two], 3)
    require(
        gap["unresolved"] > 0 and not (args.out / "cutoff/combined.patch").exists(),
        "incomplete check passed",
    )
    passing = run(args, "retained", [root], ["--caller", "let _: u8 = api::untouched();"], 0)
    require(passing["comparisons"][0]["retained"] == 1, "missed positive control")
    require(
        snapshot(root) == state and status == git(root, "status", "--porcelain=v1", "-z"),
        "edited the Git tree",
    )
    if args.nightly:
        auto = run(args, "automatic", [root], ["--vary", "compact"], 1)
        require(
            auto["discovery"]["probes"] == 3
            and auto["regressions"] == 3
            and auto["combined"]["file"] == "combined.patch",
            "automatic preflight failed",
        )
        require(
            snapshot(root) == state and status == git(root, "status", "--porcelain=v1", "-z"),
            "edited the Git tree",
        )
    print("Verified the release gate", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--nightly", action="store_true")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.binary = args.binary.resolve()
    main(args)
