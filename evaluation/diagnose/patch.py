#!/usr/bin/env python3
"""Test exact Git patches for an application, a registry failure and a conflicting member."""

import argparse
import json
import os
import shutil
import tempfile
import tomllib
from pathlib import Path

from fixture import publish, require
from verify_locked import coverage

from workspace import contents, git, run


def sandbox(base, mode):
    home = base / "cargo home"
    home.mkdir(parents=True)
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="fixture"\n[source.fixture]\ndirectory='
        + json.dumps(str(base / "registry"))
        + "\n"
    )
    env = dict(
        os.environ,
        CARGO_HOME=str(home),
        CARGO_TARGET_DIR=str(base / "target"),
        CARGO_NET_OFFLINE="true",
        RUSTC_WORKSPACE_WRAPPER="",
        RUSTC_WRAPPER="",
        CARGO_PROFILE_DEV_DEBUG="0",
        CARGO_INCREMENTAL="0",
    )
    root = base / "app with ' quotes"
    (root / "screen/src").mkdir(parents=True)
    (root / "background/src").mkdir(parents=True)
    local = mode == "local"
    interior = mode in ("interior", "uncoded")
    conflict = mode == "conflict" or interior
    (root / "Cargo.toml").write_text(
        '[workspace]\nmembers=["background","screen"]\nresolver="2"\n'
        + (
            '[workspace.dependencies]\nwire={package="codec",version="1",default-features=false}\n'
            if local
            else ""
        )
    )
    (root / "screen/Cargo.toml").write_text(
        '[package]\nname="console"\nversion="0.0.1"\nedition="2021"\n\n[dependencies]\n'
        + (
            'wire={workspace=true} # keep this alias\nadapter="1"\npaint="1"\n'
            if local
            else 'viewer="1"\n'
        )
    )
    (root / "screen/src/lib.rs").write_text(
        "pub fn show() { wire::emit(); wire::parse(); paint::hex() }\n"
        if local
        else "pub fn show() { viewer::render() }\n"
    )
    if local:
        # Workspace commands select an alternate resolver lock without
        # replacing the visible update. The edited copy must do the same.
        (root / "screen/build.rs").write_text(
            'fn main() { let lock = std::fs::read_to_string("../Cargo.lock").unwrap();\n'
            'println!("cargo:rustc-check-cfg=cfg(visible_old)");\n'
            'if lock.contains("name = \\"adapter\\"\\nversion = \\"1.0.0\\"") { println!("cargo:rustc-cfg=visible_old"); }\n}\n'
        )
        with (root / "screen/src/lib.rs").open("a") as stream:
            stream.write('#[cfg(visible_old)] compile_error!("unexpected on-disk lockfile");\n')
    (root / "background/Cargo.toml").write_text(
        '[package]\nname="assistant"\nversion="1.0.0"\nedition="2021"\n'
        + (
            '[dependencies]\nmode="1"\ncodec={version="1",default-features=false}\n'
            if conflict
            else ""
        )
    )
    (root / "background/src/lib.rs").write_text(
        "pub fn task() { codec::stable() }\n" if conflict else "pub fn task() {}\n"
    )
    codec = (
        '#[cfg(feature="emit")] pub fn emit() {}\n#[cfg(feature="parse")] pub fn parse() {}\n'
        '#[cfg(not(all(feature="strict",feature="emit")))] pub fn stable() {}\n'
    )
    if interior:
        # Only the mixed lock with adapter new and mode old is healthy
        # before the patch and broken after it. Endpoints alone miss this.
        codec = (
            '#[cfg(any(feature="emit",not(feature="strict")))] pub fn emit() {}\n'
            '#[cfg(any(feature="parse",not(feature="strict")))] pub fn parse() {}\n'
            '#[cfg(not(all(feature="emit",feature="boost",not(feature="strict"))))] pub fn stable() {}\n'
        )
    if mode == "uncoded":
        codec += '#[cfg(all(feature="emit",feature="boost",not(feature="strict")))] compile_error!("two features cannot be combined");\n'
    publish(
        base,
        "codec",
        extra='[features]\ndefault=["unused"]\nunused=[]\nemit=[]\nparse=[]\nstrict=[]\nboost=[]\n',
        code=codec,
    )
    publish(
        base, "paint", extra="[features]\nhex=[]\n", code='#[cfg(feature="hex")] pub fn hex() {}\n'
    )
    publish(
        base,
        "viewer",
        extra='[dependencies]\ncodec={version="1",default-features=false}\nadapter="1"\n',
        code="pub fn render() { codec::emit(); codec::parse() }\n",
    )
    for rev in (0, 1):
        flags = (["boost"] if interior else []) if rev else ["emit", "parse"]
        deps = (
            '[dependencies]\ncodec={version="1",default-features=false,features='
            + json.dumps(flags)
            + "}\n"
        )
        if local:
            deps += 'paint={version="1",features=' + json.dumps([] if rev else ["hex"]) + "}\n"
        publish(base, "adapter", rev, extra=deps)
        if conflict:
            publish(
                base,
                "mode",
                rev,
                extra='[dependencies]\ncodec={version="1",default-features=false,features='
                + json.dumps(["strict"] if rev else [])
                + "}\n",
            )
        run(["cargo", "generate-lockfile", "--offline"], root, env)
        if not rev:
            git(base if local else root, env, "init", "--quiet")
            git(root, env, "add", "-f", ".")
            git(root, env, "commit", "-qm", "before update")
            shutil.copyfile(root / "Cargo.lock", base / "before.lock")
    # Uncommitted source and manifest bytes belong to the user.
    with (root / "screen/src/lib.rs").open("a") as f:
        f.write("// a local change\n")
    with (root / "screen/Cargo.toml").open("a") as f:
        f.write("# local note\n")
    (root / "notes.txt").write_text("untracked\n")
    return root, env


def inventory(root):
    return sorted(
        (p["name"], p["version"], p["source"], p["checksum"])
        for p in tomllib.loads((root / "Cargo.lock").read_text())["package"]
        if "source" in p
    )


def invoke(binary, root, env, out, budget=16, selections=2):
    before = contents(root)
    # In the nested case the caller explicitly asked for report files in
    # the parent repository. Check the entire workspace, excluding that output.
    status = git(root, env, "status", "--porcelain", "--untracked-files=all", "--", ".")
    p = run(
        [
            binary,
            "diagnose",
            "--patch",
            "--audit",
            "--budget",
            str(selections),
            "--repair-budget",
            str(budget),
            "--out",
            out,
        ],
        root,
        env,
        1,
    )
    doc = json.loads((out / "diagnosis.json").read_text())
    require(
        contents(root) == before
        and git(root, env, "status", "--porcelain", "--untracked-files=all", "--", ".") == status,
        "user files or Git state changed",
    )
    require(
        doc["exit"] == 1
        and doc["trials"][0]["status"] == "pass"
        and doc["trials"][1]["status"] == "fail",
        "lost original regression",
    )
    if doc["patch"]["verified"]:
        line = next(x.strip() for x in p.stdout.splitlines() if x.strip().startswith("git -C "))
        run(["sh", "-ec", line], root, env)
        require(
            "--directory=" in line if root.parent.name == "local" else "--directory=" not in line,
            "missing Git prefix",
        )
    print(
        root.parent.name,
        "patch",
        doc["patch"]["verified"],
        doc["patch"].get("reason", ""),
        [r.get("reason", r["status"]) for r in doc["patch"]["attempts"]][:8],
        flush=True,
    )
    return doc


def large_masks(binary, doc, base, env, preview):
    """Display-only test with adjacent high masks in both comparison tables."""
    item = json.loads(json.dumps(doc))
    high = (1 << 54) - 1
    ids = {0: 0, 1: high - 1, 2: 2, 3: high}
    item["groups"] = [dict(item["groups"][i % 2], name=f"axis{i}") for i in range(54)]
    item["coverage"]["minimal_failures"] = [high]
    item["coverage"]["minimal_rollbacks"] = [high - 1]
    candidate = item["patch"]["rejected"][0]["validation"]
    candidate["regressed"] = [high - 1]
    for rows in [item["trials"], candidate["trials"]]:
        for row in rows:
            row["mask"] = ids[row["mask"]]
            if row.get("project"):
                row["project"] = f"cases/{row['mask']:04x}"
    src = base / "high.json"
    src.write_text(json.dumps(item))
    run([binary, "render", src, "--out", preview.resolve() / "high.html"], base, env)


def check(binary, base, mode, preview):
    root, env = sandbox(base, mode)
    out = base / "report"
    doc = invoke(binary, root, env, out, selections=4 if mode in ("interior", "uncoded") else 2)
    proof = doc["patch"]
    patch = out / "workspace.patch"
    if preview:
        dest = preview / mode
        dest.mkdir(parents=True)
        shutil.copyfile(out / "index.html", dest / "index.html")
        if patch.is_file():
            shutil.copyfile(patch, dest / "workspace.patch")
    if mode in ("interior", "uncoded"):
        if preview and mode == "interior":
            large_masks(binary, doc, base, env, preview)
        require(
            not proof["verified"] and not patch.exists() and not (out / "patched").exists(),
            "exported a regressing intervention",
        )
        rejected = proof["rejected"][0]["validation"]
        require(
            rejected["regressed"] == [1]
            and rejected["fixed"] == [3]
            and sorted(rejected["retained"]) == [0, 2],
            "missed the one unsafe mixed selection",
        )
        table = {t["mask"]: t for t in rejected["trials"]}
        coverage(rejected, table)
        require(
            table[1]["errors"][0]["package"] == ("codec" if mode == "uncoded" else "assistant")
            and table[1]["original"] == "pass"
            and table[1]["paired"]
            and (mode != "uncoded" or table[1]["errors"][0]["code"] == "compile_error!"),
            "missing counterexample",
        )
        print(
            "Withheld a patch that passed both endpoints but failed a previously passing mixed lock."
        )
        return
    if mode == "conflict":
        require(
            doc["isolated"]["matched"] and doc["isolated"]["request"]["package"] == "codec",
            "lost isolated intervention",
        )
        require(
            not proof["verified"] and not patch.exists(), "shipped a fix that broke another member"
        )
        require(
            any(
                any(error["package"] == "assistant" for error in probe.get("errors", []))
                for probe in proof["attempts"]
            ),
            "missing conflicting error in second member",
        )
        print("Isolated intervention rejected after it broke the other member.")
        return
    require(
        proof["verified"] and proof["path"] == "workspace.patch",
        "no verified workspace patch: " + str(proof.get("reason")),
    )
    require(
        proof["withdrawal"]["errors"] == doc["trials"][1]["errors"]
        and proof["applied"]["status"] == "pass",
        "missing application and withdrawal",
    )
    flags = {(e["package"]["name"], f) for e in proof["edits"] for f in e["features"]}
    expected = {("codec", "emit"), ("codec", "parse")}
    if mode == "local":
        expected.add(("paint", "hex"))
    require(
        flags == expected
        and all(
            e["member"] == "console" and e["manifest"] == "screen/Cargo.toml"
            for e in proof["edits"]
        ),
        "wrong features or member",
    )
    mapped = proof["validation"]
    views = {r["mask"]: r for r in mapped["trials"]}
    coverage(mapped, views)
    require(
        mapped["regressed"] == []
        and mapped["fixed"] == [1]
        and mapped["retained"] == [0]
        and mapped["coverage"]["unresolved"]["count"] == 0,
        "incomplete post-patch evidence",
    )
    omitted = set()
    for index in proof["omissions"]:
        p = proof["attempts"][index]
        remaining = {(e["package"]["name"], f) for e in p["edits"] for f in e["features"]}
        require(
            p["status"] == "fail" and remaining < expected and len(remaining) == len(flags) - 1,
            "invalid omission",
        )
        omitted.update(expected - remaining)
    require(omitted == expected, "incomplete omissions")
    replay = base / "replay"
    shutil.copytree(root, replay)
    if mode == "local":
        git(replay, env, "init", "--quiet")
    git(replay, env, "apply", "--check", patch)
    git(replay, env, "apply", patch)
    require(inventory(replay) == inventory(root), "changed a registry coordinate")
    manifest = (replay / "screen/Cargo.toml").read_text()
    require("# local note" in manifest, "lost manifest comment")
    parsed = tomllib.loads(manifest)["dependencies"]
    if mode == "local":
        require(
            "# keep this alias" in manifest
            and parsed["wire"]["workspace"]
            and "codec" not in parsed,
            "changed workspace dependency or alias",
        )
    else:
        require(
            parsed["codec"]["version"] == "=1.0.0" and not parsed["codec"]["default-features"],
            "unexpected new dependency",
        )
    command = ["cargo", "check", "--workspace", "--locked", "--offline", "--keep-going"]
    run(command, replay, dict(env, CARGO_TARGET_DIR=str(base / "pass-target")))
    for mask, row in views.items():
        require(
            row["paired"] and row["status"] == "pass" and row["project"] == f"patched/{mask:04x}",
            "wrong edited row",
        )
        run(["sh", "-ec", row["command"]], replay, env)
        require(
            inventory(out / row["project"]) == inventory(out / f"cases/{mask:04x}"),
            "changed mixed selection",
        )
    git(replay, env, "apply", "--reverse", patch)
    require(contents(replay) == contents(root), "reverse patch did not restore exact source")
    run(command, replay, dict(env, CARGO_TARGET_DIR=str(base / "fail-target")), 101)
    print("Stock Cargo and independent Git application and reversal passed.", flush=True)
    if mode == "local":
        short = base / "short"
        partial = invoke(binary, root, env, short, 1)
        require(
            not partial["patch"]["verified"]
            and len(partial["patch"]["attempts"]) == 1
            and not (short / "workspace.patch").exists(),
            "overstated budget-limited proof",
        )
        (root / "linked").symlink_to(base / "before.lock")
        unsupported = invoke(binary, root, env, base / "unsupported")
        require(
            not unsupported["patch"]["verified"] and "symlink" in unsupported["patch"]["reason"],
            "followed external link",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--only", choices=("local", "registry", "conflict", "interior", "uncoded"))
    parser.add_argument("--preview", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="branchline-patch-") as t:
        for mode in (
            [args.only] if args.only else ["local", "registry", "conflict", "interior", "uncoded"]
        ):
            check(args.binary.resolve(), Path(t).resolve() / mode, mode, args.preview)
