#!/usr/bin/env python3
"""Check a masked interaction, ordinary rollbacks, missing modules and actual release edits."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from verify import ROOT, reject, replay, require, test_dispatch, validate

sys.path.insert(0, str(ROOT / "evaluation"))
from fetch import materialize, tree

PROBE = "let _: String = api::Packet.to_string();"


def execute(args, name, folders, probe, extra, expected, direct=False):
    out = args.out / name
    cmd = [args.binary, "isolate", *folders, "--out", out, "--probe", probe, *extra]
    if direct or not args.driver:
        cmd.append("--direct")
    else:
        cmd += ["--driver", args.driver]
    proc = subprocess.run(cmd, timeout=2400, capture_output=True, text=True)
    print(name, proc.returncode, (proc.stderr + proc.stdout)[-1200:], flush=True)
    require(proc.returncode == expected, f"{name} returned {proc.returncode}")
    data = validate(json.loads((out / "report.json").read_text()))
    print(
        "::notice title=File families::"
        + json.dumps(
            dict(
                name=name,
                runs=len(data["runs"]),
                size=data["selections"],
                profiles=[
                    [p["features"], len(p["cells"]), p["failed"], p["unresolved"]]
                    for p in data["profiles"]
                ],
            )
        )
    )
    replay(out, data)
    return data


def dispatch(args):
    fixture = ROOT / "examples/dispatch"
    pair = [fixture / "before", fixture / "after"]
    config = ["--vary", "fast,rescue", "--audit"]
    d = execute(args, "dispatch", pair, PROBE, config, 1)
    test_dispatch(d)
    if args.driver:
        require(
            [len(p["cells"]) for p in d["profiles"]] == [2, 4, 4, 8], "unused files were not shared"
        )
        reject(d, lambda d: d["profiles"][0]["cells"][0]["inputs"]["text"].remove("src/display.rs"))
        reject(d, lambda d: d["profiles"][1]["cells"][-1].update(inputs=None))
    require(all(a["confirmed"] for a in d["projects"]), "failed export")
    require(
        len(d["profiles"][3]["minimal_failures"]) == 1 and d["profiles"][3]["candidate"] == "pass",
        "both endpoints pass but a combination must fail",
    )
    b = execute(
        args, "budget", pair, PROBE, ["--features", "fast,rescue", "--budget", "2"], 3, direct=True
    )
    p = b["profiles"][0]
    require(
        p["unresolved"] == "6" and not p["minimal_failures"] and not p["minimal_rollbacks"],
        "incomplete result crossed missing subsets",
    )
    require(len(b["runs"]) == 2, "violated caller budget")
    # An uncommitted tree, including paths with whitespace, is valid input.
    git = args.out / "work tree"
    pkg = git / "a member"
    shutil.copytree(pair[0], pkg)

    def command(*words):
        return subprocess.check_output(["git", *words], cwd=pkg)

    command("init", "-q", str(git))
    command("add", "src", "Cargo.toml")
    command(
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "user.name=Test",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    shutil.copytree(pair[1], pkg, dirs_exist_ok=True)
    staged = command("status", "--porcelain=v1", "-z")
    old = tree(pkg)
    report = execute(
        args,
        "git",
        [pkg, "--from", "HEAD"],
        PROBE,
        ["--features", "fast", "--no-projects", "--audit"],
        1,
    )
    require(
        report["git_base"] == command("rev-parse", "HEAD").decode().strip()
        and report["profiles"][0]["minimal_failures"][0]["paths"] == [0, 1],
        "wrong Git source",
    )
    require(
        tree(pkg) == old and command("status", "--porcelain=v1", "-z") == staged,
        "Git input changed",
    )


def wide(args):
    before = args.out / "wide-a"
    after = args.out / "wide-b"
    for folder in [before, after]:
        shutil.copytree(
            ROOT / "examples/dispatch" / ("before" if folder == before else "after"), folder
        )
        for i in range(142):
            (folder / f"src/unused-{i}.rs").write_text("// " + folder.name)
    # 145 independent file edits. Do not ask for exhaustive replay here.
    d = execute(args, "wide", [before, after], PROBE, ["--features", "fast", "--budget", "20"], 1)
    p = d["profiles"][0]
    require(
        int(p["failed"]) == 1 << 143
        and int(p["passed"]) == 3 << 143
        and p["unresolved"] == "0"
        and len(p["cells"]) == 4
        and not p["ordinary_complete"],
        "incorrect large decimal count",
    )
    require(
        p["minimal_failures"][0]["paths"] == [0, 1]
        and [r["paths"] for r in p["minimal_rollbacks"]] == [[0], [1]],
        "lost wide frontier",
    )
    require(
        all(
            not any("unused-" in path for path in a["files"]) for a in d["projects"][0]["attempts"]
        ),
        "export retained unread sources",
    )


def absence(args):
    pair = []
    for i in range(2):
        folder = args.out / f"lookup-{i}"
        pair.append(folder)
        src = folder / "src"
        src.mkdir(parents=True)
        (folder / "Cargo.toml").write_text(
            '[package]\nname="lookup"\nversion="1.0.0"\nedition="2021"\n'
        )
        (src / "lib.rs").write_text("mod message;\npub use message::VALUE;\n")
        (src / "message.rs").write_text(
            'pub const VALUE: &[u8;include_bytes!("data").len()] = include_bytes!("data");\n'
        )
        (src / "data").write_bytes(b"xx" if i else b"x")
        if i:
            (src / "message").mkdir()
            (src / "message/mod.rs").write_text("pub const VALUE:u8=1;\n")
    d = execute(args, "lookup", pair, "let _: &[u8;1] = api::VALUE;", ["--audit"], 1)
    p = d["profiles"][0]
    require(
        [p["passed"], p["failed"], p["unresolved"]] == ["1", "1", "2"],
        "ambiguous module must be unresolved",
    )
    require(
        p["minimal_failures"][0]["paths"] == [0] and not p["minimal_rollbacks"], "binary witness"
    )
    if args.driver:
        reads = p["cells"][0]["inputs"]
        require(
            "src/message/mod.rs" in reads["missing"] and "src/data" in reads["binary"],
            "missing rustc dependencies",
        )


def actual(args):
    pins = json.loads((ROOT / "evaluation/corpus.lock.json").read_text())
    releases = args.out / "releases"
    for v in ["0.7.4", "0.7.6"]:
        (pin,) = [p for p in pins if p["package"] == "arrayvec" and p["version"] == v]
        materialize(pin, args.cache, directory=releases)
    before = releases / "arrayvec-0.7.4"
    donor = releases / "arrayvec-0.7.6"
    after = releases / "proposal"
    shutil.copytree(before, after)
    shutil.copytree(donor / "src", after / "src", dirs_exist_ok=True)
    probe = "let _ = api::ArrayString::<16>::new().as_ref().len();"
    d = execute(
        args,
        "arrayvec",
        [before, after],
        probe,
        ["--vary", "std", "--no-default-features", "--audit"],
        1,
    )
    validate(d, complete=True)
    require(
        [e["path"] for e in d["edits"]] == ["src/array_string.rs", "src/arrayvec.rs"],
        "unrecognized edit pair",
    )
    small, normal = d["profiles"]
    require(small["failed"] == "0" and normal["failed"] == "2", "expected std-only issue")
    require(
        normal["minimal_failures"][0]["paths"] == [0]
        and normal["minimal_rollbacks"][0]["paths"] == [0],
        "incorrect attribution",
    )
    require(len(d["projects"]) == 1 and d["projects"][0]["confirmed"], "arrayvec project check")
    for a in d["projects"][0]["attempts"]:
        require(
            {"benches/arraystring.rs", "benches/extend.rs", "LICENSE-MIT"} <= set(a["files"]),
            "required files missing",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--driver", type=Path)
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True)
    if args.driver:
        args.driver = args.driver.resolve(strict=True)
    os.environ.update(
        CARGO_TARGET_DIR=str(args.out / "check-target"),
        CARGO_BUILD_BUILD_DIR=str(args.out / "check-target"),
    )
    dispatch(args)
    absence(args)
    if args.driver:
        wide(args)
    if args.cache:
        actual(args)
