#!/usr/bin/env python3
"""Run the frozen release on new crates. No source templates are given to Branchline."""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from unittest.mock import patch

from dependencies import CASES, EVAL, HERE, NIGHTLY, PAIRS, STABLE, identity, vendor
from replay import require
from semver import document
from verify import validate

TOOL = "cargo-semver-checks 0.52.0"


def save(path, obj):
    with path.open("x") as f:
        print(json.dumps(obj, indent=2, sort_keys=True), file=f)


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seed(case, folder, releases=PAIRS):
    return dict(
        schema=1,
        package=case,
        revisions=[
            dict(
                id="v" + row["version"],
                path=os.path.relpath(EVAL / "corpus" / identity(row), folder),
            )
            for row in releases[case]
        ],
    )


def api_control(case, env, root, releases=PAIRS):
    version = subprocess.check_output(
        ["cargo", "semver-checks", "--version"], text=True, env=env
    ).strip()
    require(version == TOOL, "different API control")
    plan = seed(case, root, releases)
    for rev in plan["revisions"]:
        rev["path"] = str((root / rev["path"]).resolve())
    before, after = [document(plan, r, root, env) for r in plan["revisions"]]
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
        cwd=root,
        capture_output=True,
        text=True,
        timeout=420,
    )
    output = proc.stderr + "\n" + proc.stdout
    require(
        proc.returncode in (0, 100) and "checks:" in output and "Summary" in output,
        f"incomplete API control for {case} (exit {proc.returncode})",
    )
    lines = [
        re.sub(r"\[ +[0-9.]+s\] ", "", line.strip())
        for line in output.splitlines()
        if any(k in line for k in ("checks:", "Summary", "FAIL", "PASS", "WARN", "Checking "))
    ]
    return dict(tool=version, release_type="minor", exit=proc.returncode, summary=lines)


def examine(case, folder, *, execute=False):
    row = dict(
        crate=case,
        versions=[r["version"] for r in PAIRS[case]],
        lock=sha(HERE / "locks" / (case + ".lock")),
    )
    require(read(folder / "seed.json") == seed(case, folder), "supplied client or wrong pair")
    target = folder / "discovery"
    d = read(target / "discovery.json")
    require(
        d["schema"] == "branchline-discovery/1"
        and not d["speculative_shadow_probes"]
        and len(d["contexts"]) == 1
        and not d["contexts"][0]["features"]
        and d["contexts"][0]["guard"] == "true"
        and d["unvisited_assignments"] == 0,
        "unexpected discovery scope",
    )
    ctx = d["contexts"][0]
    row.update(probes=d["probes"], partial=d["partial"], findings=[])
    if d["probes"] == 0:
        require(
            not (target / "plan.json").exists() and not (folder / "check").exists(),
            "unexpected check",
        )
        require(d["partial"] == ("unresolved" in ctx), "ambiguous coverage")
        return dict(row, outcome="unresolved" if d["partial"] else "untested")
    plan = read(target / "plan.json")
    require(
        d["probes"] == len(plan["probes"]) == len(plan["consumers"]) == min(ctx["proposed"], 256)
        and d["partial"] == (ctx["proposed"] > 256)
        and plan["package"] == case
        and plan["default_features"]
        and not plan["features"]
        and plan["targets"] == ["host"]
        and plan["revisions"] == seed(case, target)["revisions"],
        "discovery and plan differ",
    )
    for c, p in zip(plan["consumers"], plan["probes"], strict=True):
        require(
            c["support"] == p["when"] == "true"
            and c["id"] == p["id"]
            and c["probes"] == [p["id"]]
            and p["origin"]["rule"] not in ("inherent-shadow", "trait-method-collision"),
            "unexpected proposal",
        )
    out = folder / "check"
    result = validate(out, [], execute, edits=execute)
    r = read(out / "report.json")
    original = seed(case, out)
    require(
        r["version"] == "0.2.0"
        and r["mode"]["audit"]
        and r["mode"]["attribute"]
        and not r["mode"]["online"]
        and not r["mode"]["direct"]
        and r["toolchain"]["rustc"].startswith("rustc " + STABLE + " ")
        and r["toolchain"]["cargo"].startswith("cargo " + STABLE + " ")
        and "host: x86_64-unknown-linux-gnu" in r["toolchain"]["rustc"]
        and r["inputs"]["revisions"] == [x["path"] for x in original["revisions"]]
        and len(r["comparisons"]) == d["probes"]
        and r["counts"]["builds"] == d["probes"] * 2
        and r["family"]["plan"]["probes"] == plan["probes"]
        and r["family"]["plan"]["consumers"] == plan["consumers"],
        "wrong toolchain or report inputs",
    )
    audits = {(a["client"], a["revision"]): a for a in r["study"]["audit"]}
    row.update(
        outcome="checked",
        comparisons=result["comparisons"],
        audits=result["audits"],
        disagreements=r["study"]["disagreements"],
        skipped=r["study"]["skipped_audits"],
        report=sha(out / "report.json"),
    )
    for ci, comparison in enumerate(r["comparisons"]):
        p = plan["probes"][ci]
        require(comparison["client"] == p["id"], "reordered proposal")
        for w in comparison["witnesses"]:
            require(
                comparison["regressed"]["count"] == 1
                and all(
                    audits[(ci, side)]["predicted"] == audits[(ci, side)]["observed"] == status
                    for side, status in enumerate(("pass", "fail"))
                ),
                "missing independent audit",
            )
            folder_w = out / w["path"]
            require(
                (folder_w / "before/src/lib.rs").read_bytes()
                == (folder_w / "after/src/lib.rs").read_bytes(),
                "different client sources",
            )
            causes = [
                {k: c[k] for k in ("file", "first", "last", "edit")}
                for c in w["causes"]
                if c["verified"]
            ]
            row["findings"].append(
                dict(
                    client=p["id"],
                    origin=p["origin"],
                    code=w["diagnostic"]["code"],
                    path=w["path"],
                    causes=causes,
                    minimal=w["statement_minimal"],
                )
            )
    require(
        len(row["findings"]) == result["witnesses"] == result["comparisons"].get("regressed", 0),
        "unconfirmed or duplicate finding",
    )
    if not execute and row["findings"]:
        row["api"] = read(folder / "api.json")
        require(
            row["api"]["tool"] == TOOL
            and row["api"]["exit"] in (0, 100)
            and row["api"]["release_type"] == "minor"
            and any("checks:" in text for text in row["api"]["summary"]),
            "missing API control",
        )
    return row


def run(binary, case, dest, cache):
    folder = dest / case
    folder.mkdir()
    save(folder / "seed.json", seed(case, folder))
    with tempfile.TemporaryDirectory(prefix="branchline-panel-") as tmp:
        root = Path(tmp).resolve()
        env = vendor(case, root, cache)
        docs = dict(env, RUSTUP_TOOLCHAIN=NIGHTLY)
        host = dict(env, RUSTUP_TOOLCHAIN=STABLE)
        target = folder / "discovery"
        disc = subprocess.run([binary, "discover", folder / "seed.json", "--out", target], env=docs)
        proposal = read(target / "discovery.json")
        require(
            disc.returncode == (3 if proposal["partial"] or not proposal["probes"] else 0),
            "unexpected discovery status",
        )
        if proposal["probes"]:
            proc = subprocess.run(
                [
                    binary,
                    "check",
                    target / "plan.json",
                    "--audit",
                    "--attribute",
                    "--out",
                    folder / "check",
                ],
                env=host,
            )
            require(
                proc.returncode in (0, 1, 3)
                and proc.returncode == read(folder / "check/report.json")["exit"],
                "unexpected check status",
            )
        with patch.dict(os.environ, host):
            row = examine(case, folder, execute=True)
        if row["findings"]:
            result = api_control(case, docs, root)
            save(folder / "api.json", result)
            row["api"] = result
        save(folder / "receipt.json", row)
        require(examine(case, folder) == row, "offline results diverged")
        print("HELD_OUT", case, row["outcome"], row["probes"], len(row["findings"]), flush=True)


def publish_text(case, folder):
    """Emit a bounded, portable copy of the raw text records for offline checking."""
    files = {}
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.suffix in (".html", ".sarif", ".md"):
            continue
        name = path.relative_to(folder).as_posix()
        require(
            not path.is_symlink() and path.suffix in (".json", ".toml", ".lock", ".rs"),
            "unexpected output",
        )
        text = path.read_text()
        require(
            not any(s in text for s in ("github_pat_", "ghp_", "BEGIN PRIVATE KEY", "/Users/")),
            "private data in output",
        )
        files[name] = text
    data = json.dumps(files, separators=(",", ":")).encode()
    packed = base64.b64encode(zlib.compress(data, 9)).decode()
    if len(packed) > 550000:
        print("LARGE_RECORD", case, len(packed))
        return
    for n in range(0, len(packed), 2400):
        print("CASE_DATA", case, n // 2400, packed[n : n + 2400])
    print("CASE_SHA", case, hashlib.sha256(data).hexdigest(), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--case", choices=CASES, action="append")
    p.add_argument("--shard", type=int, choices=range(4))
    p.add_argument("--emit", action="store_true", help="emit portable records in the job log")
    args = p.parse_args()
    folder = args.out.resolve()
    require(not (args.case and args.shard is not None), "choose one schedule")
    names = args.case or (CASES if args.shard is None else CASES[args.shard :: 4])
    if args.binary:
        require(
            subprocess.check_output([args.binary, "--version"], text=True).strip()
            == "branchline 0.2.0",
            "wrong tool",
        )
        folder.mkdir(exist_ok=True, parents=True)
    problems = []
    for name in names:
        try:
            print("Examining", name, flush=True)
            if args.binary:
                run(args.binary.resolve(), name, folder, args.cache)
            require(
                examine(name, folder / name) == read(folder / name / "receipt.json"),
                "receipt mismatch",
            )
            if args.emit:
                publish_text(name, folder / name)
        except Exception as exc:
            print("RECHECK", name, type(exc).__name__, str(exc)[:300], file=sys.stderr, flush=True)
            problems.append(name)
    require(not problems, f"incomplete cases {problems}")
    print("Verified", len(names), "release comparisons")
