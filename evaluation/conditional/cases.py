#!/usr/bin/env python3
"""Build reproducible alternatives from independently verified crate archives."""

import argparse
import itertools
import json
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

from fixtures import require, validate, verify_reads
from inputs import source, tree

CASES = {
    "linux": ("linux-raw-sys", "0.11.0", "0.12.0"),
    "unicode": ("regex-syntax", "0.8.4", "0.8.6"),
    "memchr": ("memchr", "2.7.4", "2.7.5"),
    "vector": ("memchr", "2.7.5", "2.7.6"),
    "inference": ("regex-syntax", "0.8.4", "0.8.6"),
}
UNICODE = ["age", "bool", "case", "gencat", "perl", "script", "segment"]
ADDITION = b"""
// Controlled additive change. This is not part of either release.
impl core::borrow::Borrow<[u8]> for crate::hir::Hir {
    fn borrow(&self) -> &[u8] { &[] }
}
"""


def edits(name, old, new):
    a = tree(old)
    b = tree(new)
    groups = defaultdict(list)
    for path in sorted(a.keys() & b.keys()):
        if not (path.startswith("src/") and path.endswith(".rs") and a[path] != b[path]):
            continue
        parts = path.split("/")
        if name == "linux":
            if len(parts) != 3:
                continue
            group = parts[1]
        elif name in ("unicode", "inference"):
            if parts[1] != "unicode_tables":
                continue
            group = Path(path).stem
        else:
            group = path[4:-3].replace("/", "-")
        groups[group].append(path)
    return dict(groups)


def requests(name):
    if name == "linux":
        switches = ["net", "io_uring", "errno"]
        forward = {"general": "true", "std": "true", **{k: k for k in switches}}
        probes = {
            "flags": "let _ = api::general::O_RDONLY;",
            "permission": "let _ = api::general::S_IRUSR;",
        }
    elif name in ("unicode", "inference"):
        switches = UNICODE
        forward = {"unicode-" + k: k for k in switches}
        probes = {
            "parser": 'let _ = api::Parser::new().parse("abc");',
            "escape": 'let _ = api::escape("sample");',
        }
        if name == "inference":
            probes["borrow"] = (
                "let h = api::hir::Hir::empty(); let _ = core::borrow::Borrow::borrow(&h);"
            )
    else:
        switches = ["std", "alloc"]
        forward = {k: k for k in switches}
        probes = {
            "forward": 'let _ = api::memchr(5, b"sample");',
            "reverse": 'let _ = api::memrchr(5, b"sample");',
        }
    support = "true"
    if name in ("unicode", "inference"):
        support = " && ".join(
            f"!({left} && {right})" for left, right in itertools.combinations(switches, 2)
        )
    return dict(
        features=switches,
        support=support,
        forward=forward,
        default_features=False,
        targets=["host"],
        probes=[dict(id=k, body=v) for k, v in probes.items()],
        consumers=[dict(id="library", probes=list(probes))],
    )


def save(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def prepare(name, root):
    root.mkdir(parents=True)
    pkg, before, after = CASES[name]
    old = source(pkg, before, root / "inputs", root / "cache")
    new = source(pkg, after, root / "inputs", root / "cache")
    changes = edits(name, old, new)
    require(bool(changes), "no source alternatives")
    revisions = [dict(id="base", path="base")]
    shutil.copytree(old, root / "base")
    for revision, paths in changes.items():
        dest = root / revision
        shutil.copytree(old, dest)
        for path in paths:
            if name == "inference":
                with (dest / path).open("ab") as f:
                    f.write(ADDITION)
            else:
                shutil.copyfile(new / path, dest / path)
        revisions.append(dict(id=revision, path=revision))
    desc = dict(
        name=name,
        package=pkg,
        baseline=before,
        donor=after,
        controlled=name == "inference",
        changes=changes,
    )
    save(root / "edits.json", desc)
    plan = dict(schema=1, package=pkg, revisions=revisions, **requests(name))
    save(root / "plan.json", plan)
    print(
        "::notice title=Prepared::"
        + json.dumps([name, len(changes), sum(map(len, changes.values()))])
    )
    return root / "plan.json"


def summary(report):
    r = report["study"].get("revisions") or {}
    return dict(
        cohorts=list(map(len, r.get("cohorts", []))),
        excluded=list(r.get("excluded", {}).values())[:2],
        reused=r.get("reused"),
        observations=len(r.get("observations", [])),
        untracked=r.get("untracked"),
        stored_bytes=r.get("stored_bytes"),
        **report["counts"],
    )


def run(binary, driver, plan, out, audit=False):
    args = [
        binary,
        "check",
        plan,
        "--out",
        out,
        "--driver",
        driver,
        "--share-revisions",
        "--max-checks",
        "4000",
        "--max-reductions",
        "0",
    ]
    if audit:
        args.append("--audit")
    proc = subprocess.run(args, timeout=3600, stdout=subprocess.PIPE, text=True)
    require(proc.returncode in (0, 1, 3), f"check failed {proc.returncode}: {proc.stdout[-800:]}")
    report = json.loads((out / "report.json").read_text())
    print("::notice title=Coverage::" + json.dumps(summary(report)))
    for r in report["runs"]:
        if r["status"] == "unknown":
            print("::notice title=Unresolved::" + json.dumps(r)[:420])
            break
    validate(out, [], audit)
    verify_reads(plan, report)
    study = report["study"]
    require(not study["disagreements"] and not study["skipped_audits"], "audit discrepancy")
    if audit:
        require(len(study["audit"]) == report["counts"]["builds"], "incomplete control")
    require(report["study"]["revisions"]["reused"] > 0, "all compiler input traces rejected")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("work", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--driver", type=Path)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    plan = prepare(args.case, args.work.resolve())
    if args.binary:
        run(args.binary.resolve(), args.driver.resolve(), plan, plan.parent / "shared", args.audit)
