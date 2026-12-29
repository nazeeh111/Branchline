#!/usr/bin/env python3
"""Compare real Cargo workspace selections, preserving an uncommitted checkout."""

import argparse
import json
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from fixture import require, setup
from verify_locked import coverage


def run(command, root, env, code=0):
    p = subprocess.run(command, cwd=root, env=env, text=True, capture_output=True, timeout=1200)
    require(
        p.returncode == code,
        f"{command[:2]} returned {p.returncode}\n{p.stdout[-500:]}\n{p.stderr[-500:]}",
    )
    return p


def git(root, env, *args):
    return run(
        [
            "git",
            "-c",
            "user.name=Branchline test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        root,
        env,
    ).stdout.strip()


def contents(root):
    return {
        p.relative_to(root): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.parts and ".branchline" not in p.parts
    }


def check(binary, root, save):
    env = setup(root)
    work = root / "parent" / "demo app"
    work.parent.mkdir()
    git(work.parent, env, "init", "--quiet")
    shutil.copytree(root / "original", work)
    git(work, env, "add", "Cargo.toml", "Cargo.lock", "src/lib.rs")
    git(work, env, "commit", "--quiet", "-m", "tested baseline")
    first = git(work, env, "rev-parse", "HEAD")
    (work / "src/lib.rs").write_text("pub fn untouched() -> usize { 42 }\n")
    shutil.copyfile(root / "latest/Cargo.lock", work / "Cargo.lock")
    (work / "stdout").write_text("local stdout\n")
    (work / "stderr").write_text("local stderr\n")
    before = contents(work)
    status = git(work, env, "status", "--porcelain", "--untracked-files=all")
    report = root / "result with ' quotes"
    result = run([binary, "diagnose", "--out", report, "--audit"], work / "src", env, 1)
    print(result.stdout)
    doc = json.loads((report / "diagnosis.json").read_text())
    table = {r["mask"]: r for r in doc["trials"]}
    coverage(doc, table)
    require(
        doc["workspace"]["base"] == first
        and len(table) == 16
        and doc["coverage"]["unresolved"]["count"] == 0
        and doc["coverage"]["minimal_failures"] == [3, 12]
        and set(doc["coverage"]["minimal_rollbacks"]) == {7, 9, 10},
        "different workspace result",
    )
    require(
        doc["isolated"]["matched"] and doc["isolated"]["client"] == "reader@1.0.0",
        "missing minimized witness",
    )
    require(all(t["paired"] for t in table.values()), "missing clean workspace replay")
    for mask, row in table.items():
        fail = (mask & 3 == 3 and not mask & 4) or mask & 12 == 12
        require(
            (row["status"] == "fail") == fail and (row["status"] == "pass") == (not fail),
            "incorrect cell",
        )
        if mask in (0, 3, 15, 7, 9, 10):
            # Use a real POSIX shell with the recorded command under a quoted path.
            # This is trusted test-owned code. No report supplied by a user runs here.
            args = shlex.split(row["command"])
            require(
                args[0:2] == ["cargo", "--config"]
                and args[3:] == ["check", "--workspace", "--locked", "--keep-going"]
                and args[2].endswith(f'/cases/{mask:04x}/Cargo.lock"'),
                "wrong standalone command",
            )
            p = run(["sh", "-ec", row["command"]], work, env, 101 if fail else 0)
            require(("E0425" in p.stderr) == fail, "ordinary Cargo disagreed")
    require(
        contents(work) == before
        and git(work, env, "status", "--porcelain", "--untracked-files=all") == status,
        "workspace or Git state changed",
    )
    # Check a fresh report with a low budget. Neither of the two endpoints implies an interior result.
    short = root / "partial"
    run(
        [
            binary,
            "diagnose",
            "--workspace",
            work,
            "--base-lock",
            root / "original/Cargo.lock",
            "--out",
            short,
            "--budget",
            "2",
            "--repair-budget",
            "0",
        ],
        root,
        env,
        1,
    )
    partial = json.loads((short / "diagnosis.json").read_text())
    coverage(partial, {t["mask"]: t for t in partial["trials"]})
    require(
        partial["coverage"]["unresolved"]["count"] == 14 and partial["isolated"] is None,
        "overclaimed partial workspace evidence",
    )
    # A malformed base is rejected without writes to the repository.
    broken = root / "broken.lock"
    broken.write_text("not a lock")
    run([binary, "diagnose", "--base-lock", broken, "--out", root / "bad"], work, env, 2)
    require(contents(work) == before, "bad input changed the checkout")
    # Deliberately invalidate the baseline selection against a changed live manifest.
    (work / "Cargo.toml").write_text((work / "Cargo.toml").read_text() + 'alpha="=1.0.1"\n')
    dirty = contents(work)
    out = root / "unresolved"
    run([binary, "diagnose", "--from", first, "--out", out], work, env, 3)
    missing = json.loads((out / "diagnosis.json").read_text())
    require(
        missing["exit"] == 3
        and missing["unresolved"]
        and not missing["trials"]
        and contents(work) == dirty,
        "an invalid baseline was used",
    )
    if save:
        save.mkdir(parents=True)
        for label, src in (("full", report), ("partial", short), ("unresolved", out)):
            shutil.copyfile(src / "index.html", save / (label + ".html"))
    print(
        "Verified all 16 combinations, 2 minimal failures, 3 rollbacks, Git baseline, quoted paths and budget gaps."
    )


def compatibility(binary, root):
    env = setup(root)
    work = root / "latest"
    snapshot = contents(work)
    out = root / "legacy"
    p = run([binary, "diagnose", "--base-lock", root / "original", "--out", out], work, env, 3)
    doc = json.loads((out / "diagnosis.json").read_text())
    require(
        doc["exit"] == 3
        and "1.97" in doc["unresolved"]
        and not doc["trials"]
        and contents(work) == snapshot
        and "unresolved" in p.stderr,
        "unsupported Cargo too permissive",
    )
    print("An older Cargo ignored the isolated lockfile. No result was inferred.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("binary", type=Path)
    cli.add_argument("--old-cargo", action="store_true")
    cli.add_argument("--preview", type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix="workspace cases ") as tmp:
        folder = Path(tmp).resolve()
        if args.old_cargo:
            compatibility(args.binary.resolve(), folder)
        else:
            check(args.binary.resolve(), folder, args.preview)
