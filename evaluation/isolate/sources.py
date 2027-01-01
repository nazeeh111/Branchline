#!/usr/bin/env python3
"""Independently reconstruct edits and replay trusted rollback diffs with Git and Cargo."""

import argparse
import itertools
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from verify import outcome, primary, raw_identity, require, validate


def snapshot(root):
    result = {}
    for directory, dirs, files in os.walk(root):
        parent = Path(directory)
        if parent == root:
            dirs[:] = [d for d in dirs if d != "target"]
        dirs[:] = [d for d in dirs if d not in (".git", ".branchline")]
        for name in dirs + files:
            path = parent / name
            require(
                not path.is_symlink()
                and name not in (".cargo", ".env")
                and not name.startswith(".env."),
                "unsupported file in trusted input",
            )
        for name in files:
            if name not in (".git", ".branchline"):
                path = parent / name
                result[path.relative_to(root).as_posix()] = path.read_bytes()
    return result


def restore(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as out:
            out.write(data)


def variable(s):
    return s.startswith("src/") and s != "src/main.rs" and not s.startswith("src/bin/")


def check_declaration(edit, a, b):
    """Check that the human-readable name occurs at the selected coordinates.

    This independent lexical check never grants semantic evidence. The Rust
    producer defines the alignment. The exact byte comparisons below establish
    what was built, including any whitespace and non-declaration fragments.
    """
    label = edit.get("declaration")
    if label is None:
        return
    side = "after" if edit["hunk"]["after"]["count"] else "before"
    r = edit["hunk"][side]
    block = (b if side == "after" else a)[r["start"] : r["end"]].decode()
    kind, _, name = label.partition(" ")
    require(
        kind
        in {
            "impl",
            "fn",
            "mod",
            "const",
            "static",
            "trait",
            "struct",
            "enum",
            "type",
            "union",
            "macro",
        },
        "unknown declaration kind",
    )
    tokens = re.findall(r"\w+", block)
    if kind == "macro":
        kind = "macro_rules"
    require(kind in tokens, "different declaration kind")
    tokens = iter(tokens[tokens.index(kind) + 1 :])
    if kind in ("fn", "type", "const") and "::" in name and not label.endswith("…"):
        name = name.rsplit("::", 1)[1]
    terms = re.findall(r"\w+", name)
    if label.endswith("…"):
        terms = terms[:-1]
    require(all(t in tokens for t in terms), "declaration label and source disagree")


def bind(data, base, new):
    changed = sorted(s for s in base.keys() | new.keys() if base.get(s) != new.get(s))
    require(
        [s for s in changed if variable(s)] == sorted({e["path"] for e in data["edits"]}),
        "different file set",
    )
    require(
        [s for s in changed if not variable(s)] == data.get("frozen", []),
        "different package boundary",
    )
    for path, chunk in itertools.groupby(data["edits"], key=lambda e: e["path"]):
        edits = list(chunk)
        a, b = base.get(path), new.get(path)
        ends = [0, 0]
        for e in edits:
            require(
                e["before_bytes"] == (None if a is None else len(a))
                and e["after_bytes"] == (None if b is None else len(b)),
                "file length changed",
            )
            if not e.get("hunk"):
                continue
            check_declaration(e, a, b)
            gaps = []
            for i, (blob, side) in enumerate([(a, "before"), (b, "after")]):
                lines = e["hunk"][side]
                offsets = [0] + [k + 1 for k, v in enumerate(blob) if v == 10]
                if offsets[-1] != len(blob):
                    offsets.append(len(blob))
                begin = lines["line"] - 1
                require(
                    offsets[begin] == lines["start"]
                    and offsets[begin + lines["count"]] == lines["end"],
                    "incorrect line numbers",
                )
                gaps.append(blob[ends[i] : lines["start"]])
                ends[i] = lines["end"]
            require(gaps[0] == gaps[1], "omitted source changes")
        if edits[-1].get("hunk"):
            require(a[ends[0] :] == b[ends[1] :], "omitted suffix changes")


def selection(base, proposal, edits, chosen, actual):
    result = (proposal if actual else base).copy()
    for path, changes in itertools.groupby(enumerate(edits), key=lambda it: it[1]["path"]):
        group = list(changes)
        if not group[0][1].get("hunk"):
            i = group[0][0]
            blob = proposal if i in chosen else base
            if path in blob:
                result[path] = blob[path]
            else:
                result.pop(path, None)
            continue
        # Start at the proposed bytes and undo absent edits back-to-front.
        # The producer goes forwards from the baseline.
        blob = proposal[path]
        for i, e in reversed(group):
            if i in chosen:
                continue
            x, y = e["hunk"]["before"], e["hunk"]["after"]
            blob = blob[: y["start"]] + base[path][x["start"] : x["end"]] + blob[y["end"] :]
        result[path] = blob
    return result


def git(root, patch, undo=False):
    flags = ["--reverse"] if undo else []
    # A test directory can be nested inside the checkout. Git can silently
    # skip every path in that situation, even when called with --no-index.
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(root.resolve().parent), LC_ALL="C")
    for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        env.pop(key, None)
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "apply",
            "--verbose",
            "--whitespace=nowarn",
            *flags,
            "-",
        ],
        input=patch,
        stderr=subprocess.PIPE,
        cwd=root,
        env=env,
        timeout=60,
    )
    require(
        proc.returncode == 0 and b"Skipped patch" not in proc.stderr,
        proc.stderr.decode(errors="replace")[-600:],
    )


def check(profile, lock, root, expected):
    caller = root / "client"
    (caller / "src").mkdir(exist_ok=True, parents=True)
    (caller / "src/lib.rs").write_text(profile["caller"])
    (caller / "Cargo.toml").write_text(profile["manifest"])
    lock_path = caller / "Cargo.lock"
    lock_path.write_text(lock)
    with tempfile.TemporaryDirectory(prefix="separate build ") as folder:
        env = dict(
            os.environ,
            CARGO_ENCODED_RUSTFLAGS="",
            CARGO_TARGET_DIR=folder,
            CARGO_BUILD_BUILD_DIR=folder,
            RUSTC_WRAPPER="",
            RUSTC_WORKSPACE_WRAPPER="",
        )
        for k in (
            "RUSTFLAGS",
            "CARGO_RESOLVER_LOCKFILE_PATH",
            "BRANCHLINE_INPUT_LOG",
            "BRANCHLINE_INPUT_ROOT",
            "CARGO_BUILD_TARGET",
        ):
            env.pop(k, None)
        target = profile["actual_target"]
        require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.+-]*", target), "invalid target")
        cmd = [
            "cargo",
            "--config",
            "resolver.lockfile-path=" + json.dumps(str(lock_path)),
            "check",
            "--lib",
            "--offline",
            "--locked",
            "--no-default-features",
            "--target",
            target,
            "--message-format=json",
        ]
        if profile.get("local"):
            cmd.extend(["--features", ",".join(profile["local"])])
        proc = subprocess.run(cmd, cwd=caller, env=env, capture_output=True, text=True, timeout=600)
    require(lock_path.read_text() == lock, "lock changed")
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    require(events and events[-1]["reason"] == "build-finished", "incomplete Cargo observation")
    api = [
        e
        for e in events
        if e["reason"] == "compiler-artifact"
        and Path(e["manifest_path"]).parent == root / "api"
        and Path(e["target"]["src_path"]) == root / "api/src/lib.rs"
        and e["target"]["kind"][0] in ("lib", "rlib")
    ]
    require(
        len(api) == 1
        and not api[0]["fresh"]
        and sorted(api[0]["features"]) == expected["resolved"],
        "wrong candidate",
    )
    if outcome(expected) == "pass":
        require(proc.returncode == 0 and events[-1]["success"], proc.stderr[-450:])
        return
    require(
        outcome(expected) == "fail" and proc.returncode == 101 and not events[-1]["success"],
        "missing caller failure",
    )
    errors = {
        raw_identity(e["message"], s)
        for e in events
        if e["reason"] == "compiler-message"
        and Path(e["manifest_path"]).parent == caller
        and e["message"]["level"] == "error"
        and e["message"]["code"]
        for s in e["message"]["spans"]
        if s["is_primary"] and s["file_name"] == "src/lib.rs"
    }
    require(
        primary(expected) & errors,
        "different caller failure",
    )


def verify(root, earlier, later, compile_projects):
    data = validate(json.loads((root / "report.json").read_text()))
    base, new = snapshot(earlier), snapshot(later)
    bind(data, base, new)
    edits = data["edits"]
    all_edits = set(range(len(edits)))
    require(
        selection(base, new, edits, all_edits, True) == new
        and selection(base, new, edits, set(), False) == base,
        "endpoints",
    )
    for case in data["projects"]:
        if not case["confirmed"]:
            continue
        p = data["profiles"][case["profile"]]
        if case["failure"] is not None:
            left, right = [], p["minimal_failures"][case["failure"]]["paths"]
        else:
            edge = p["switches"][case["switch"]]
            left, right = edge["passing"], edge["failing"]
        for sel, a in zip([left, right], case["attempts"], strict=True):
            api = root / case["directory"] / a["side"] / "api"
            wanted = selection(base, new, edits, set(sel), False)
            require(
                snapshot(api) == {k: wanted[k] for k in a["files"]},
                "wrong exported compiler sources",
            )
    for patch in data.get("patches", []):
        if patch["reason"]:
            continue
        diff = (root / patch["file"]).read_bytes()
        require(diff == patch["diff"].encode(), "diff changed")
        fixed = selection(base, new, edits, all_edits - set(patch["edits"]), True)
        with tempfile.TemporaryDirectory(prefix="receipt replay ") as name:
            directory = Path(name).resolve()
            api = directory / "api"
            restore(api, new)
            for phase, mapping in enumerate([new, fixed, new]):
                if phase:
                    git(api, diff, undo=phase == 2)
                require(snapshot(api) == mapping, "the patch does not select the reported bytes")
                if compile_projects:
                    for i, p in enumerate(data["profiles"]):
                        trial = patch["trials"][phase * len(data["profiles"]) + i]
                        check(p, patch["locks"][i], directory, data["runs"][trial])
                require(snapshot(api) == mapping, "Cargo changed the project")
        print("Verified", patch["file"], "against the complete candidate", flush=True)
    require(snapshot(earlier) == base and snapshot(later) == new, "comparison inputs changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("report", "before", "after"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--replay", action="store_true", help="Compile the trusted input snapshots")
    args = parser.parse_args()
    verify(args.report, args.before, args.after, args.replay)
