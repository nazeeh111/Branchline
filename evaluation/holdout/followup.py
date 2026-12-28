#!/usr/bin/env python3
"""Check post-study parser and attribution changes without altering the held-out results."""

import argparse
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from dependencies import CASES, HERE, NIGHTLY, STABLE, vendor
from replay import require
from study import publish_text, read, save, seed, sha
from verify import validate

CASES_TO_REPEAT = [name for name in CASES if (HERE / "results" / name / "api.json").is_file()] + [
    "typenum"
]


def inspect(case, root, execute=False):
    original = HERE / "results" / case
    previous = read(original / "receipt.json")
    data = read(root / "discovery/discovery.json")
    require(
        read(root / "seed.json") == seed(case, root)
        and data["partial"] is False
        and not data["unvisited_assignments"]
        and not data["speculative_shadow_probes"]
        and len(data["contexts"]) == 1
        and not data["contexts"][0]["features"]
        and data["contexts"][0]["proposed"] == data["probes"],
        "incomplete discovery",
    )
    note = dict(
        crate=case,
        original=sha(original / "receipt.json"),
        probes=data["probes"],
        verified=0,
        joint=0,
        previously_verified=sum(bool(w["causes"]) for w in previous["findings"]),
        edits=[],
    )
    if data["probes"] == 0:
        require(case == "typenum" and previous["outcome"] == "unresolved", "lost discovery")
        return note
    folder = root / "check"
    plan = read(root / "discovery/plan.json")
    if case != "typenum":
        old = read(original / "discovery/plan.json")
        require(
            plan["probes"] == old["probes"] and plan["consumers"] == old["consumers"],
            "different clients",
        )
    checked = validate(folder, [], execute, edits=execute)
    doc = read(folder / "report.json")
    require(
        plan["revisions"] == seed(case, root / "discovery")["revisions"]
        and doc["family"]["plan"] == plan
        and doc["mode"]["audit"]
        and doc["mode"]["attribute"]
        and not doc["mode"]["online"]
        and doc["toolchain"]["rustc"].startswith("rustc " + STABLE + " ")
        and checked["audits"] == data["probes"] * 2
        and not doc["study"]["skipped_audits"]
        and not doc["study"]["disagreements"]
        and not doc["counts"]["unknown_builds"],
        "different schedule, compiler or tool inputs",
    )
    note.update(
        report=sha(folder / "report.json"),
        comparisons=checked["comparisons"],
        audits=checked["audits"],
    )
    old_codes = {w["client"]: w["code"] for w in previous["findings"]}
    codes = {}
    for row in doc["comparisons"]:
        for witness in row["witnesses"]:
            code = witness["diagnostic"]["code"]
            edits = witness["causes"]
            successes = [e for e in edits if e["verified"]]
            codes[row["client"]] = code
            require(len(successes) <= 1, "ambiguous interventions")
            note["verified"] += len(successes)
            note["joint"] += sum(
                e["edit"].startswith("remove derived Clone and Copy") for e in successes
            )
            note["edits"].append(
                dict(
                    client=row["client"],
                    code=code,
                    verified=[
                        dict(file=e["file"], first=e["first"], last=e["last"], operation=e["edit"])
                        for e in successes
                    ],
                )
            )
    if case != "typenum":
        require(
            previous["comparisons"] == checked["comparisons"] and old_codes == codes,
            "changed judgments",
        )
    return note


def rerun(case, binary, folder, cache):
    folder.mkdir(parents=True, exist_ok=False)
    save(folder / "seed.json", seed(case, folder))
    with tempfile.TemporaryDirectory(prefix="bl-followup-") as scratch:
        env = vendor(case, Path(scratch).resolve(), cache)
        discover = folder / "discovery"
        proc = subprocess.run(
            [binary, "discover", folder / "seed.json", "--out", discover],
            env=dict(env, RUSTUP_TOOLCHAIN=NIGHTLY),
        )
        data = read(discover / "discovery.json")
        require(
            not data["partial"] and proc.returncode == (0 if data["probes"] else 3),
            f"incomplete discovery for {case}: {str(data)[:450]}",
        )
        stable = dict(env, RUSTUP_TOOLCHAIN=STABLE)
        if data["probes"]:
            result = subprocess.run(
                [
                    binary,
                    "check",
                    discover / "plan.json",
                    "--out",
                    folder / "check",
                    "--attribute",
                    "--audit",
                ],
                env=stable,
            )
            require(result.returncode in (0, 1), "incomplete build")
        with patch.dict(os.environ, stable):
            note = inspect(case, folder, True)
        save(folder / "receipt.json", note)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--case", choices=CASES_TO_REPEAT)
    p.add_argument("--emit", action="store_true")
    args = p.parse_args()
    for name in [args.case] if args.case else CASES_TO_REPEAT:
        base = args.root.resolve() / name
        if args.binary:
            rerun(name, args.binary.resolve(), base, args.cache)
        row = inspect(name, base)
        require(row == read(base / "receipt.json"), "wrong follow-up record")
        print(
            "FOLLOW_UP",
            name,
            row["probes"],
            row["previously_verified"],
            row["verified"],
            row["joint"],
            flush=True,
        )
        if args.emit:
            publish_text(name, base)
