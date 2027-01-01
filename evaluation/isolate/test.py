#!/usr/bin/env python3
"""Check a masked interaction, ordinary rollbacks, missing modules and actual release edits."""

import argparse
import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from sources import bind, snapshot
from sources import verify as verify_sources
from verify import ROOT, reject, replay, require, test_dispatch, validate

sys.path.insert(0, str(ROOT / "evaluation"))
from fetch import materialize, tree

PROBE = "let _: String = api::Packet.to_string();"


def execute(args, name, folders, probe, extra, expected, direct=False):
    out = args.out / name
    cmd = [args.binary, "isolate", *folders, "--out", out, *extra]
    if probe is not None:
        cmd += ["--probe", probe]
    if direct or args.direct:
        cmd.append("--direct")
    elif args.driver:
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
    if not args.direct:
        require(
            [len(p["cells"]) for p in d["profiles"]] == [2, 4, 4, 8], "unused files were not shared"
        )
        if d["driver"]:
            reject(d, lambda record: record["profiles"][1]["cells"][0].update(observer=0))
            reject(
                d, lambda record: record["profiles"][1]["cells"][0]["inputs"]["dependencies"].pop()
            )
        key = "text" if d["driver"] else "dependencies"
        reject(d, lambda d: d["profiles"][0]["cells"][0]["inputs"][key].remove("src/display.rs"))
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
    # Explicit output under the checkout must not count as a source mutation.
    out = pkg / "analysis"
    proc = subprocess.run(
        [args.binary, "isolate", pkg, "--direct", "--probe", PROBE, "--budget", "2", "--out", out],
        capture_output=True,
        text=True,
        timeout=300,
    )
    require(
        proc.returncode == 3 and (out / "report.json").is_file(),
        "local output lease counted as edit",
    )
    require(
        all(tree(pkg)[key] == digest for key, digest in old.items()), "modified original sources"
    )


def proof_boundaries(args):
    # The same code and label at another source site do not prove that
    # the issue detected under the old manifest survived the transition.
    folders = [args.out / "sites old", args.out / "sites new"]
    for side, root in enumerate(folders):
        (root / "src").mkdir(parents=True)
        (root / "Cargo.toml").write_text(
            '[workspace]\n[package]\nname="sites"\nversion="0.1.0"\nedition="2021"\n[features]\nalt=[]\n'
            + ('default=["alt"]\n' if side else "default=[]\n")
        )
        (root / "src/lib.rs").write_text(
            "pub fn first()->u8 { 1 }\npub fn other()->u8 { 2 }\n"
            if not side
            else '#[cfg(not(feature="alt"))]\npub fn first()->u16 {1}\npub fn other()->u8 {2}\n'.replace(
                "pub fn other()", '#[cfg(not(feature="alt"))]\npub fn other()'
            )
            + '#[cfg(feature="alt")]\npub fn first()->u8 {1}\n#[cfg(feature="alt")]\npub fn other()->u16 {2}\n'
        )
    d = execute(
        args,
        "sites",
        folders,
        "let _: u8 = api::first();\nlet _: u8 = api::other();",
        ["--source-only", "--audit", "--patch"],
        1,
        direct=True,
    )
    (p,) = d["patches"]
    require(not p["file"] and "different failure" in p["reason"], "matched a different call site")
    before = d["runs"][1]["diagnostics"][0]
    after = d["runs"][p["trials"][0]]["diagnostics"][0]
    require(
        before["line"] != after["line"]
        and all(before[k] == after[k] for k in ("message", "code", "label")),
        "site test did not isolate the location",
    )
    # A new declaration with a repeated name is a separate insertion.
    pair = [args.out / "same old", args.out / "same new"]
    for side, root in enumerate(pair):
        (root / "src").mkdir(parents=True)
        (root / "Cargo.toml").write_text(
            '[workspace]\n[package]\nname="mirror"\nversion="0.1.0"\nedition="2021"\n[features]\ncompat=[]\n'
        )
        (root / "src/lib.rs").write_text(
            "pub struct Key;\nimpl Key {\n"
            + (
                '    #[cfg(not(feature="compat"))]\n    pub fn read(&self)->u16 {2}\n'
                if side
                else ""
            )
            + '    #[cfg(feature="compat")]\n    pub fn read(&self)->u8 {1}\n}\n'
        )
    probe = "trait Ext {fn read(&self)->u8;} impl Ext for api::Key {fn read(&self)->u8{0}} let _:u8=api::Key.read();"
    d = execute(
        args,
        "same",
        pair,
        probe,
        ["--items", "--vary", "compat", "--patch", "--audit"],
        1,
        direct=True,
    )
    validate(
        d, requests=[{"target": "host", "features": []}, {"target": "host", "features": ["compat"]}]
    )
    (e,) = d["edits"]
    (patch,) = d["patches"]
    require(
        e["declaration"] == "fn Key::read"
        and e["hunk"]["before"]["count"] == 0
        and patch["file"] == "rollback-1.patch"
        and len(patch["trials"]) == 6,
        "failed to isolate a cfg sibling",
    )
    trial = patch["trials"][0]
    reject(d, lambda x: x["runs"][trial]["diagnostics"][0].update(line=999))
    reject(
        d, lambda x: x["runs"][trial]["diagnostics"][0].update(trait_candidates=["Wrong", "Set"])
    )
    verify_sources(args.out / "same", *pair, True)
    fake = copy.deepcopy(d)
    fake["edits"][0]["declaration"] = "fn Key::unrelated"
    try:
        bind(fake, snapshot(pair[0]), snapshot(pair[1]))
    except ValueError:
        pass
    else:
        raise AssertionError("accepted unrelated declaration")
    # A disputed result cannot keep the conclusions, but it keeps its lock history.
    q = copy.deepcopy(d)
    q.update(exit=4, patches=[], projects=[])
    q["joint"].update(
        passed="0",
        failed="0",
        unresolved="2",
        minimal_rollbacks=[],
        stopped="a profile was quarantined",
    )
    q["runs"] = q["runs"][:trial]
    q["profiles"][0].update(
        disagreement="forced for validation",
        passed="0",
        failed="0",
        unresolved="2",
        minimal_rollbacks=[],
        minimal_failures=[],
        switches=None,
    )
    validate(q)
    reject(q, lambda x: x["profiles"][0]["trials"][1].update(lock_from=None))


def minimized(args):
    roots = [args.out / "reduce before", args.out / "reduce after"]
    for i, root in enumerate(roots):
        (root / "src").mkdir(parents=True)
        (root / "Cargo.toml").write_text(
            '[workspace]\n[package]\nname="list"\nversion="0.1.0"\nedition="2021"\n'
        )
        (root / "src/lib.rs").write_text("pub fn read()->" + ("u16" if i else "u8") + "{2}\n")
    plan = args.out / "seed.json"
    plan.write_text(
        json.dumps(
            dict(
                schema=1,
                package="list",
                targets=["host"],
                features=["active", "inert"],
                support="active && !inert",
                forward={},
                revisions=[
                    dict(id=name, path=str(path))
                    for name, path in zip(["old", "new"], roots, strict=True)
                ],
                probes=[dict(id="read", body="let _discard = 5u8;\nlet _:u8=api::read();")],
            )
        )
    )
    out = args.out / "comparison"
    proc = subprocess.run(
        [args.binary, "check", plan, "--out", out], capture_output=True, text=True, timeout=800
    )
    require(proc.returncode == 1, proc.stderr[-400:])
    witness = out / "witnesses/0000"
    w = json.loads((witness / "replay.json").read_text())
    require(
        w["reductions"] == 1 and len(w["removals"]) == 1, "expected one real statement reduction"
    )
    d = execute(
        args, "reduced", roots, None, ["--witness", witness, "--patch", "--audit"], 1, direct=True
    )
    require(
        d["probe"] == "let _:u8=api::read();"
        and d["profiles"][0]["local"] == ["active"]
        and all(r["local"] == ["active"] for r in d["runs"]),
        "lost the minimized caller or cfg",
    )
    reject(d, lambda x: x["runs"][1].update(local=[]))
    verify_sources(args.out / "reduced", *roots, True)
    for side in ["before", "after"]:
        path = witness / side / "src/lib.rs"
        path.write_text(path.read_text().replace("api::read()", "api::fake()"))
    result = subprocess.run(
        [args.binary, "isolate", *roots, "--witness", witness, "--out", args.out / "forged"],
        capture_output=True,
        text=True,
        timeout=90,
    )
    require(
        result.returncode == 2 and "recorded query" in result.stderr,
        "two changed callers were accepted",
    )


def scripted(args):
    root = args.out / "scripted inputs"
    pair = [root / "old", root / "new"]
    for i, folder in enumerate(pair):
        (folder / "src").mkdir(parents=True)
        (folder / "Cargo.toml").write_text(
            '[package]\nname="generator"\nversion="0.0.1"\nedition="2021"\n[workspace]\n'
        )
        (folder / "src/lib.rs").write_text('include!(concat!(env!("OUT_DIR"), "/value.rs"));\n')
        (folder / "build.rs").write_text(
            "fn main() {\n"
            '    let on = |p| std::fs::read_to_string(p).unwrap() == "1";\n'
            '    let t = if on("src/left.txt") && !on("src/right.txt") { "u16" } else { "u8" };\n'
            '    let root = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap());\n'
            '    std::fs::write(root.join("value.rs"), format!("pub fn read()->{t} {{ 1 }}")).unwrap();\n'
            "}\n"
        )
        for name in ("left", "right"):
            (folder / f"src/{name}.txt").write_text(str(i))
    original = tree(root)
    probe = "let _: u8 = api::read();"
    refused = subprocess.run(
        [
            args.binary,
            "isolate",
            *pair,
            "--probe",
            probe,
            "--direct",
            "--out",
            args.out / "refused",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    require(
        refused.returncode == 2 and "--allow-build-script" in refused.stderr,
        "build script permitted without opt-in",
    )
    d = execute(args, "scripted", pair, probe, ["--allow-build-script", "--audit"], 1, direct=True)
    (p,) = d["profiles"]
    require(
        d["allow_build_script"]
        and d["source_mode"] == "direct"
        and p["ordinary_complete"]
        and (p["passed"], p["failed"], p["unresolved"]) == ("3", "1", "0")
        and p["candidate"] == "pass"
        and p["minimal_failures"][0]["paths"] == [0]
        and d["projects"][0]["confirmed"]
        and all(c["inputs"] is None for c in p["cells"]),
        "missed an invisible build-script input",
    )
    reject(d, lambda x: x.update(source_mode="dep-info"))
    verify_sources(args.out / "scripted", *pair, True)
    require(original == tree(root), "scripted checks changed input")
    for folder in pair:
        (folder / "marker").mkdir()
    result = subprocess.run(
        [
            args.binary,
            "isolate",
            *pair,
            "--probe",
            probe,
            "--allow-build-script",
            "--out",
            args.out / "empty",
        ],
        capture_output=True,
        text=True,
        timeout=160,
    )
    require(
        result.returncode == 2 and "empty directory" in result.stderr,
        "lost an empty marker directory",
    )
    for folder in pair:
        (folder / "marker").rmdir()
    for folder in pair:
        (folder / "build.rs").write_text('fn main() { std::fs::write("unwanted", "x").unwrap(); }')
    original = tree(root)
    result = subprocess.run(
        [
            args.binary,
            "isolate",
            *pair,
            "--probe",
            probe,
            "--allow-build-script",
            "--out",
            args.out / "mutation",
        ],
        capture_output=True,
        text=True,
        timeout=360,
    )
    require(
        result.returncode == 2
        and "changed the private" in result.stderr
        and original == tree(root),
        "a source-mutating build was accepted",
    )


def limited(args):
    fixture = ROOT / "examples/dispatch"
    pair = [fixture / "before", fixture / "after"]
    data = execute(
        args, "fair", pair, PROBE, ["--budget", "8", "--vary", "fast,rescue"], 1, direct=True
    )
    require(
        len(data["profiles"]) == 4
        and len(data["runs"]) == 8
        and all(len(p["controls"]) == 2 and p["unresolved"] == "6" for p in data["profiles"]),
        "an earlier profile exhausted the budget",
    )
    probe = (
        "trait Client { fn code(&self); } impl Client for api::Packet { fn code(&self) {} } "
        + PROBE
    )
    d = execute(args, "local-item", pair, probe, ["--features", "fast", "--audit"], 1)
    require(
        d["caller_barrier"]
        and d["source_mode"] == "direct"
        and d["profiles"][0]["ordinary_complete"],
        "a local trait implementation was projected",
    )
    reject(d, lambda x: x.update(source_mode="dep-info"))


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
    if d["driver"]:
        reads = p["cells"][0]["inputs"]
        require(
            "src/message/mod.rs" in reads["missing"] and "src/data" in reads["binary"],
            "missing rustc dependencies",
        )

    elif not args.direct:
        require(
            "src/data" in p["cells"][0]["inputs"]["dependencies"], "missing binary rustc dependency"
        )


def environment(args):
    pair = []
    for i in range(2):
        root = args.out / f"env-control-{i}"
        src = root / "src"
        src.mkdir(parents=True)
        pair.append(root)
        (root / "Cargo.toml").write_text(
            '[package]\nname="observe-mode"\nversion="0.1.0"\nedition="2021"\n'
        )
        (src / "lib.rs").write_text(
            'mod a; mod b;\npub const N:usize=if a::A && !b::B && option_env!("BRANCHLINE_INPUT_LOG").is_none() {2} else {1};\n'
        )
        for name in ["a", "b"]:
            (src / (name + ".rs")).write_text(
                f"pub const {name.upper()}:bool = {'true' if i else 'false'};\n"
            )
    probe = "let _: [u8;1] = [0; api::N];"
    for name, flags in [("env", []), ("env-audit", ["--audit"])]:
        d = execute(args, name, pair, probe, flags, 1)
        p = d["profiles"][0]
        require(
            p["baseline"] == p["candidate"] == "pass"
            and p["failed"] == "1"
            and p["minimal_failures"][0]["paths"] == [0],
            "observer changed the outcome",
        )
        require(
            all(not cell["inputs"] for cell in p["cells"]),
            "transferred environment-dependent trace",
        )


def toolchain(args):
    if os.name != "posix":
        return
    # Simulate a rustup directory override with a different commit hash.
    before = ROOT / "examples/dispatch/before"
    after = ROOT / "examples/dispatch/after"
    check = args.out / "version-probe"
    check.write_text(
        "#!/bin/sh\n" + 'if [ "$1" = "-Vv" ] && [ "$PWD" != "$EXPECTED_CWD" ]; then\n'
        '  "$BASE_COMPILER" -Vv | sed "s/^commit-hash:.*/commit-hash: different-in-scratch/"\n'
        'else\n  exec "$BASE_COMPILER" "$@"\nfi\n'
    )
    check.chmod(0o700)
    out = args.out / "mismatched"
    env = dict(
        os.environ,
        EXPECTED_CWD=str(ROOT),
        BASE_COMPILER=os.environ.get("RUSTC") or "rustc",
        RUSTC=str(check),
    )
    result = subprocess.run(
        [args.binary, "isolate", before, after, "--probe", PROBE, "--direct", "--out", out],
        cwd=ROOT,
        env=env,
        timeout=240,
        capture_output=True,
        text=True,
    )
    require(
        result.returncode == 2
        and "toolchain changes" in result.stderr
        and not (out / "report.json").exists(),
        result.stderr[:400] or "wrong compiler identity accepted",
    )


def registry_client(args):
    from diagnose.fixture import publish

    root = args.out / "registry test"
    home = root / "home"
    home.mkdir(parents=True)
    publish(root, "ordinary-helper", code="pub fn read()->u8 { 1 }\n")
    outside = root / "must remain absent.lock"
    (home / "config.toml").write_text(
        "[resolver]\nlockfile-path="
        + json.dumps(str(outside))
        + '\n[source.crates-io]\nreplace-with="fixture"\n[source.fixture]\ndirectory='
        + json.dumps(str(root / "registry"))
        + "\n"
    )
    pair = []
    for i in range(2):
        folder = root / str(i)
        pair.append(folder)
        (folder / "src").mkdir(parents=True)
        (folder / "Cargo.toml").write_text(
            '[package]\nname="other-leaf"\nversion="0.2.0"\nedition="2021"\n'
            '[workspace]\nmembers=["xtask"]\n[dependencies]\nordinary-helper="1"\n'
        )
        (folder / "src/lib.rs").write_text(
            "pub fn count()->" + ("u16" if i else "u8") + " {ordinary_helper::read().into()}\n"
        )
        (folder / "xtask/src").mkdir(parents=True)
        (folder / "xtask/src/main.rs").write_text("fn main() {}\n")
        (folder / "xtask/Cargo.toml").write_text(
            '[package]\nname="other-task"\nversion="1.0.0"\nedition="2021"\n'
        )
    original = os.environ.get("CARGO_HOME")
    try:
        os.environ["CARGO_HOME"] = str(home)
        data = execute(args, "registry", pair, "let _: u8 = api::count();", ["--audit"], 1)
        require(
            data["source_mode"] == "direct"
            and all(c["inputs"] is None for c in data["profiles"][0]["cells"]),
            "external sharing",
        )
        require(not outside.exists(), "replay changed a lockfile outside the test")
    finally:
        if original is None:
            os.environ.pop("CARGO_HOME", None)
        else:
            os.environ["CARGO_HOME"] = original


def combined(args):
    pair = []
    for i in range(2):
        root = args.out / f"complement-{i}"
        src = root / "src"
        src.mkdir(parents=True)
        pair.append(root)
        (root / "Cargo.toml").write_text(
            '[package]\nname="complement"\nversion="0.1.0"\nedition="2021"\n[features]\na=[]\nb=[]\n'
        )
        (src / "lib.rs").write_text(
            '#[cfg(feature="a")] mod left;\n#[cfg(feature="a")] pub use left::value;\n'
            '#[cfg(feature="b")] mod right;\n#[cfg(feature="b")] pub use right::value;\n'
        )
        for name in ["left", "right"]:
            (src / (name + ".rs")).write_text(
                "pub fn value()->" + ("u16" if i else "u8") + " { 7 }\n"
            )
    d = execute(
        args,
        "joint",
        pair,
        "let _: u8 = api::value();",
        ["--vary", "a,b", "--support", "(a && !b) || (b && !a)", "--audit", "--patch"],
        1,
    )
    require(
        d["joint"]["minimal_rollbacks"] == [[0, 1]]
        and d["joint"]["passed"] == "1"
        and d["joint"]["failed"] == "3",
        "joint rollback required",
    )
    require(
        [p["minimal_rollbacks"][0]["paths"] for p in d["profiles"]] == [[0], [1]],
        "a different rollback for each build",
    )
    require(
        len(d["patches"]) == 1 and d["patches"][0]["file"] == "rollback-1.patch",
        "joint verification failed",
    )
    reject(d, lambda data: data["joint"].update(minimal_rollbacks=[[0]]))
    reject(d, lambda data: data["patches"][0]["trials"].pop())
    reject(d, lambda data: data["profiles"][0]["switches"][0].update(contexts="999"))
    verify_sources(args.out / "joint", *pair, True)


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

    witness = ROOT / "evaluation/results/linux/arrayvec-branchline-1/witnesses/0000"
    imported = execute(
        args,
        "imported",
        [before, donor],
        None,
        ["--source-only", "--witness", witness, "--audit"],
        1,
    )
    validate(imported, complete=True)
    require(
        imported["witness"]["diagnostic"]["code"] == "E0282"
        and imported["probe"] == probe
        and imported["source_only"]
        and "Cargo.toml" in imported["frozen"]
        and not imported["defaults"]
        and imported["profiles"][0]["features"] == ["std"]
        and imported["profiles"][0]["minimal_failures"][0]["paths"] == [0],
        "failed to repeat the historical witness",
    )
    reject(imported, lambda d: d["witness"]["diagnostic"].update(code="E0000"))
    item = execute(
        args,
        "items",
        [before, donor],
        None,
        ["--source-only", "--witness", witness, "--items", "--patch", "--budget", "8"],
        1,
        direct=True,
    )
    (choice,) = item["patches"]
    (pivot,) = choice["edits"]
    require(
        len(item["runs"]) == 8
        and item["edits"][pivot]["declaration"].startswith("impl AsRef<Path>")
        and choice["file"] == "rollback-1.patch"
        and item["projects"][0]["confirmed"],
        "failed to isolate the impl within eight checks",
    )
    reject(item, lambda doc: doc.update(priority=[pivot, pivot]))
    reject(item, lambda doc: doc.update(units="files"))
    verify_sources(args.out / "items", before, donor, True)
    detailed = execute(
        args,
        "hunks",
        [before, donor],
        None,
        [
            "--source-only",
            "--witness",
            witness,
            "--audit",
            "--split",
            "src/array_string.rs",
            "--patch",
            "--budget",
            "512",
        ],
        1,
    )
    p = detailed["profiles"][0]
    require(
        [p["passed"], p["failed"], p["unresolved"]] == ["32", "16", "16"]
        and p["ordinary_complete"],
        "expected 64 audited selections",
    )
    require(
        not p["minimal_failures"] and p["minimal_rollbacks"][0]["paths"] == [3],
        "an invalid subset must block absolute minimality",
    )
    (edge,) = p["switches"]
    require(
        edge["edit"] == 3
        and edge["breaks"]
        and edge["when"] == ["1*****"]
        and edge["contexts"] == "16"
        and edge["passing"] == [0]
        and edge["failing"] == [0, 3],
        "missing import prerequisite",
    )
    require(
        detailed["projects"][0]["switch"] == 0 and detailed["projects"][0]["confirmed"],
        "missing conditional reproduction",
    )
    require(
        detailed["patches"][0]["file"] == "rollback-1.patch"
        and "AsRef<Path>" in detailed["patches"][0]["diff"],
        "missing candidate rollback",
    )
    reject(detailed, lambda data: data["profiles"][0]["switches"][0].update(when=["******"]))
    reject(detailed, lambda data: data["edits"][2]["hunk"]["before"].update(start=0))
    reject(detailed, lambda data: data["projects"][0].update(switch=3))
    verify_sources(args.out / "hunks", before, donor, True)
    wrong = args.out / "different"
    shutil.copytree(before, wrong)
    (wrong / "src/lib.rs").write_text("pub struct Unrelated;\n")
    mismatch = execute(
        args, "masked-error", [before, wrong], None, ["--witness", witness, "--audit"], 3
    )
    require(
        mismatch["profiles"][0]["unresolved"] == "1"
        and not mismatch["profiles"][0]["minimal_failures"],
        "attributed a different diagnostic to the witness",
    )
    # The first-generation Linux archive omitted every run owner. Its
    # exact replay remains usable only under the one matching consumer.
    challenge = args.out / "legacy"
    challenge.mkdir()
    shutil.copytree(witness, challenge / "witnesses/0000")
    legacy = json.loads((witness.parent.parent / "report.json").read_text())

    def refuse(report, label):
        (challenge / "report.json").write_text(json.dumps(report))
        p = subprocess.run(
            [
                args.binary,
                "isolate",
                before,
                donor,
                "--witness",
                challenge / "witnesses/0000",
                "--source-only",
                "--out",
                challenge / label,
            ],
            text=True,
            capture_output=True,
            timeout=180,
        )
        require(
            p.returncode == 2 and not (challenge / label / "report.json").exists(),
            f"accepted {label}",
        )

    refuse(dict(legacy, evidence_version=2), "ownerless-modern")
    mixed = copy.deepcopy(legacy)
    mixed["runs"][0]["client"] = 0
    refuse(mixed, "mixed-format")
    other = copy.deepcopy(legacy)
    other["family"]["plan"]["consumers"].append(
        dict(other["family"]["plan"]["consumers"][0], id="second")
    )
    other["family"]["clients"].append(dict(other["family"]["clients"][0], id="second"))
    refuse(other, "ambiguous-legacy")
    disabled = copy.deepcopy(legacy)
    next(p for p in disabled["family"]["plan"]["probes"] if p["id"] == "text")["when"] = "false"
    refuse(disabled, "inactive-legacy")
    altered = args.out / "altered"
    shutil.copytree(witness.parent.parent, altered)
    project = altered / "witnesses/0000"
    (project / "after/src/lib.rs").write_text("fn different() {}\n")
    result = subprocess.run(
        [
            args.binary,
            "isolate",
            before,
            donor,
            "--source-only",
            "--witness",
            project,
            "--out",
            altered / "result",
        ],
        text=True,
        capture_output=True,
        timeout=180,
    )
    require(
        result.returncode == 2 and "callers differ" in result.stderr, "accepted a changed witness"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--driver", type=Path)
    parser.add_argument("--direct", action="store_true")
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
    toolchain(args)
    dispatch(args)
    limited(args)
    scripted(args)
    if not args.driver and not args.direct:
        proof_boundaries(args)
        minimized(args)
        p = execute(
            args,
            "projected",
            [ROOT / "examples/dispatch/before", ROOT / "examples/dispatch/after"],
            PROBE,
            ["--features", "fast", "--budget", "4", "--no-projects"],
            1,
        )
        text = (args.out / "projected/summary.md").read_text()
        require(
            p["profiles"][0]["controls_missing"]
            and "Inferred selection after reverting" in text
            and "example pair relies" in text,
            "implied direct support for an inferred point",
        )
    absence(args)
    environment(args)
    combined(args)
    registry_client(args)
    if not args.direct:
        wide(args)
    if args.cache:
        actual(args)
