#!/usr/bin/env python3
"""Repeat the 11 first-break checks with joint implementation removal and individual restoration."""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from recheck import HERE, STABLE, VERSIONS, check, read, require, save, sha, validate, vendor

CASES = ["bstr", "serde_bytes", "thin-vec", "tinystr", "tracing-core", "uuid"]


def plans(name, target):
    original = HERE / "results" / name
    for c in read(original / "receipt.json")["clients"]:
        stem = c["id"]
        baseline = read(original / (stem + ".json"))
        for r in baseline["revisions"]:
            r["path"] = os.path.relpath((original / r["path"]).resolve(), target)
        yield stem, baseline, c


def inspect(name, folder):
    rows = []
    for stem, plan, reference in plans(name, folder):
        root = folder / stem
        require(read(folder / (stem + ".json")) == plan, "input changed")
        stats = validate(root, [], False)
        before = read(HERE / "results" / name / "first" / stem / "report.json")
        data = read(root / "report.json")
        comparison = data["comparisons"][0]
        (witness,) = comparison["witnesses"]
        (old,) = before["comparisons"][0]["witnesses"]
        require(
            stats["comparisons"] == dict(regressed=1, retained=1)
            and stats["audits"] == 4
            and witness["diagnostic"] == old["diagnostic"]
            and data["mode"]["attribute"]
            and not data["study"]["disagreements"]
            and data["family"]["plan"]
            == dict(before["family"]["plan"], revisions=plan["revisions"])
            and all(
                (root / witness["path"] / side / "src/lib.rs").read_bytes()
                == (
                    HERE / "results" / name / "first" / stem / old["path"] / side / "src/lib.rs"
                ).read_bytes()
                for side in ("before", "after")
            ),
            "changed a client, upgrade or compiler outcome",
        )
        verified = [c for c in witness["causes"] if c["verified"]]
        require(len(verified) <= 1, "unexpected repeated result")
        first = verified[0] if verified else {}
        sites = first.get("impl_set", {}).get("sites", [])
        prior = reference["causes"]
        if prior:
            require(
                len(prior) == 1
                and prior[0] == dict(edit=first["edit"], file=first["file"], line=first["first"])
                and not sites,
                "lost a previous single edit",
            )
        observed = [s["first"] for s in sites if s["retained"] is not None]
        rows.append(
            dict(
                client=stem,
                code=witness["diagnostic"]["code"],
                source=first.get("file"),
                single=first.get("first") if not sites else None,
                jointly_removed=[s["first"] for s in sites],
                restored=observed,
                sha256=sha(root / "report.json"),
            )
        )
    return dict(
        package=name,
        clients=rows,
        audits=4 * len(rows),
        confirmed=sum(bool(r["single"] or r["restored"]) for r in rows),
    )


def run(binary, name, folder):
    folder.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="bl-impl-sets-") as tmp:
        env = vendor(name, Path(tmp).resolve(), None, VERSIONS, HERE / "locks")
        stable = dict(env, RUSTUP_TOOLCHAIN=STABLE)
        for stem, plan, _ in plans(name, folder):
            path = folder / (stem + ".json")
            save(path, plan)
            check(binary, path, folder / stem, stable, True)
            data = read(folder / stem / "report.json")
            witness = data["comparisons"][0]["witnesses"][0]
            if not any(c["verified"] for c in witness["causes"]):
                results = [
                    (
                        c["edit"],
                        data["runs"][c["intervention"]]["status"]
                        if c["intervention"] is not None
                        else "none",
                    )
                    for c in witness["causes"]
                ]
                print("::warning title=Unconfirmed intervention::" + json.dumps([stem, results]))
    save(folder / "receipt.json", inspect(name, folder))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--case", choices=CASES)
    args = p.parse_args()
    for name in [args.case] if args.case else CASES:
        folder = args.directory.resolve() / name
        if args.binary:
            run(args.binary.resolve(), name, folder)
        report = inspect(name, folder)
        require(read(folder / "receipt.json") == report, "summary drift")
        print(
            "::notice title=Implementation results::" + json.dumps(report, separators=(",", ":")),
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(
            "::error title=Intervention check::" + str(e)[:650].replace("\n", " "), file=sys.stderr
        )
        raise
