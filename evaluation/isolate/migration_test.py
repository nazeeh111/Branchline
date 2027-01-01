#!/usr/bin/env python3
"""Verify client edits against both library releases and every requested downstream build."""

import argparse
import copy
import json
from pathlib import Path

from migration_evidence import verify_migrations
from preflight_mutations import rejected
from preflight_test import run
from sources import snapshot
from verify import ROOT, require

from preflight import verify


def library(root, package, code, extra):
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        f'[workspace]\n[package]\nname="{package}"\nversion="1.0.0"\nedition="2021"\n{extra}\n'
    )
    (root / "src/lib.rs").write_text(code)


def check(args):
    args.out.mkdir(parents=True)
    dial = ROOT / "examples/dial"
    for name in ("original", "candidate", "display"):
        require((dial / name / "Cargo.toml").is_file(), "missing meter example")
    fixed = run(
        args,
        "qualify",
        [dial / "original", dial / "candidate"],
        ["--downstream", dial / "display", "--vary", "panel", "--migrate"],
        1,
    )
    (edit,) = fixed["migrations"]
    require(
        edit["file"] == "migration-000.patch"
        and not edit["adapters"]
        and edit["changes"][0]["replacement"] == "DisplayLevel::level(&sensor)"
        and len(edit["runs"]) == 12,
        "expected a dual-release qualification",
    )
    verify(args.out / "qualify", True)

    old, new, client, retained = [args.out / k for k in ["old", "new", "metrics", "archive"]]
    keep = "pub struct Entry;\nimpl Entry { pub fn value() -> u8 { 17 } }\n"
    old_api = (
        keep + '#[cfg(feature="compat")]\n#[inline]\npub fn fetch() -> u8 { Entry::value() }\n'
    )
    for folder, src in [(old, old_api), (new, keep + "pub fn added() -> u8 { 23 }\n")]:
        library(folder, "table-codec", src, "[features]\ncompat=[]")
    dependency = '[dependencies]\nwire={package="table-codec",version="1",features=["compat"]}\n'
    library(client, "screen", "mod front;\nmod back;\n", dependency + "[features]\nextra=[]")
    # Same basename on both sides of a module tree. An earlier Unicode
    # character also distinguishes character columns from UTF-8 byte offsets.
    for name in ["front", "back"]:
        p = client / "src" / name
        p.mkdir()
        (p / "mod.rs").write_text("mod signal;\n")
        src = 'pub trait Output {\n    fn read() -> u8 { let _ = "μ"; wire::fetch() }\n}\n'
        if name == "back":
            src = '#[cfg(feature="extra")]\n' + src
        (p / "signal.rs").write_text(src)
    library(retained, "archive", "pub fn read() -> u8 { wire::Entry::value() }\n", dependency)
    original = {p: snapshot(p) for p in [old, new, client, retained]}
    flags = [
        "--downstream",
        client,
        "--downstream",
        retained,
        "--vary",
        "extra",
        "--trace-budget",
        "1",
        "--migrate",
    ]
    data = run(args, "clients", [old, new], flags, 1)
    require(
        data["regressions"] == 2 and not data["unresolved"] and not data["combined"]["file"],
        "a budget cutoff in upstream search must not change client verdicts",
    )
    (migration,) = data["migrations"]
    require(
        migration["file"] == "migration-000.patch"
        and len(migration["runs"]) == 12
        and len(migration["changes"]) == 4
        and len(migration["adapters"]) == 2
        and {a["file"] for a in migration["adapters"]}
        == {"src/front/signal.rs", "src/back/signal.rs"}
        and all(
            a["features"] == ["compat"] and a["imports"] == ["wire::Entry"]
            for a in migration["adapters"]
        ),
        f"wrong client scope or copied declarations. {migration.get('reason')}",
    )
    root = args.out / "clients"
    verify(root, True)
    comparison = json.loads((root / "check/report.json").read_text())

    def reject(name, edit):
        changed = copy.deepcopy(data)
        edit(changed["migrations"][0])
        rejected(name, lambda: verify_migrations(root, changed, comparison, False))

    reject("lost build", lambda g: g["goals"].pop())
    reject("wrong consumer", lambda g: g.update(index=1))
    reject("wrong release", lambda g: g["runs"][0].update(revision="candidate"))
    reject("changed source", lambda g: g["adapters"][0].update(start=0))
    reject("unrelated rewrite", lambda g: g["changes"][0].update(replacement="unused"))
    reject("drifted diff", lambda g: g.update(diff=g["diff"] + "\n"))
    reject("wrong rollback", lambda g: g["runs"][-1].update(status="pass", diagnostics=[]))
    reject("changed dependency", lambda g: g["runs"][2].update(dependency_edge=None))
    reject("bad imports", lambda g: g["adapters"][0].update(imports=["another::Item"]))
    require(
        all(snapshot(p) == s for p, s in original.items()), "changed supplied client or library"
    )

    # The declaration can be copied but the candidate no longer exposes
    # the helper type. Never export this diff even if the old build passed.
    lost = args.out / "lost"
    library(lost, "table-codec", "pub fn added() -> u8 { 23 }\n", "[features]\ncompat=[]")
    veto = run(
        args,
        "blocked",
        [old, lost],
        ["--downstream", client, "--trace-budget", "1", "--migrate"],
        1,
    )
    (attempt,) = veto["migrations"]
    require(
        not attempt["file"]
        and attempt["reason"]
        and len(attempt["runs"]) == 6
        and not (args.out / "blocked/migration-000.patch").exists(),
        "accepted an unusable client patch",
    )
    print(
        "Verified isolated client edits, checked trait qualification and rejected altered evidence",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.binary = args.binary.resolve(strict=True)
    args.out = args.out.resolve()
    check(args)
