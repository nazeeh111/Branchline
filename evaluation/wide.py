#!/usr/bin/env python3
"""A 48-flag stress test with an independently chosen finite Cargo sample."""

import argparse
import hashlib
import json
import os
import random
import subprocess
import tempfile
from copy import deepcopy
from pathlib import Path

from certificate import Proof, validate
from oracle import build_project, enabled, parse_stream
from replay import require

HERE = Path(__file__).resolve().parent
PLAN = HERE / "plans/arrayvec-wide.json"
MODES = {
    "complete": ([], 1),
    "limited": (["--max-contexts", "1"], 3),
    "unconfirmed": (["--max-witnesses", "0"], 3),
    "exhausted": (["--max-checks", "0"], 3),
}
WIDTH = 48
SIZE = 1 << WIDTH


def schedule():
    # Corners, every one-bit perturbation of each corner and a fixed seeded
    # set. The sample is independent of the observed outputs and implementation.
    masks = {0, 3, SIZE - 1, SIZE - 4}
    for i in range(WIDTH):
        masks.update((1 << i, SIZE - 1 - (1 << i)))
    rng = random.Random(1689)
    while len(masks) < 256:
        masks.add(rng.getrandbits(WIDTH))
    return sorted(masks)


def ordinary(work):
    plan = json.loads(PLAN.read_text())
    require(
        len(plan["features"]) == WIDTH and plan["features"][:2] == ["std", "text"],
        "unexpected variable order",
    )
    env = dict(
        os.environ,
        CARGO_TARGET_DIR=str(work / "target"),
        CARGO_INCREMENTAL="0",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
        CARGO_NET_OFFLINE="true",
        CARGO_TERM_COLOR="never",
    )
    for key in ("CARGO_BUILD_TARGET", "CARGO_BUILD_BUILD_DIR", "BRANCHLINE_COMPILER_REQUEST"):
        env.pop(key, None)
    data = {}
    for rev in plan["revisions"]:
        folder = work / rev["id"]
        api = build_project(plan, PLAN.parent, rev, folder)
        rows = []
        for mask in schedule():
            local = enabled(plan["features"], mask)
            cmd = [
                "cargo",
                "check",
                "--lib",
                "--no-default-features",
                "--offline",
                "--message-format=json",
            ]
            if local:
                cmd.extend(["--features", ",".join(local)])
            proc = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, timeout=600)
            (row,) = parse_stream(proc.stdout, folder, api)
            ok, features, upstream, codes = row
            require(
                proc.returncode == (0 if ok else 101)
                and (features == local if ok else bool(codes)),
                "unexpected Cargo result",
            )
            rows.append(dict(mask=mask, passed=ok, upstream=upstream, codes=codes))
        data[rev["id"]] = rows
    return data


def verify_sample(out, sample):
    raw = json.loads((out / "complete/report.json").read_text())
    plan = raw["family"]["plan"]
    require(set(sample) == {r["id"] for r in plan["revisions"]}, "incorrect sampled releases")
    total = 0
    for i, rev in enumerate(plan["revisions"]):
        rows = sample[rev["id"]]
        require([o["mask"] for o in rows] == schedule(), "incomplete Cargo sample")
        (world,) = [w for w in raw["study"]["worlds"] if w["revision"] == i]
        for r in rows:
            mask = r["mask"]
            node = world["passed"]
            while node >= 2:
                step = raw["family"]["decision_nodes"][node - 2]
                node = step["on" if (mask >> step["var"] & 1) else "off"]
            expected = not (i == 1 and mask & 3 == 3)
            require(
                r["passed"] == bool(node) == expected
                and r["upstream"] == (["std"] if mask & 1 else [])
                and (not r["codes"] if expected else "E0282" in r["codes"]),
                f"disagreement in {rev['id']} at {mask}",
            )
            total += int(not expected)
    return dict(
        assignments=len(schedule()), cargo_checks=len(schedule()) * 2, failed=total, disagreements=0
    )


def adversarial(out):
    path = out / "complete"
    report = json.loads((path / "report.json").read_text())
    # A replay that did not confirm the projected error can legitimately
    # consume a slot while leaving the original comparison unresolved.
    attempt = json.loads((out / "unconfirmed/report.json").read_text())
    attempt["mode"]["max_witnesses"] = 1
    attempt["runs"] = deepcopy(report["runs"])
    attempt["counts"]["cargo_checks"] = report["counts"]["cargo_checks"]
    attempt["runs"][-1].update(status="unknown", diagnostics=[], detail="missing compiler output")
    Proof(path, PLAN, attempt).verify(False)
    for change in (
        "plan",
        "demand",
        "fact",
        "wrap",
        "count",
        "when",
        "minimum",
        "parent",
        "replay",
        "quarantine",
        "witness-budget",
        "refinement-mode",
        "unearned-reduction",
        "unclaimed-replay",
        "duplicate-pair",
    ):
        d = deepcopy(report)
        row = d["comparisons"][0]
        if change == "plan":
            d["family"]["plan"]["probes"][-1]["body"] = "let _=0;"
        elif change == "demand":
            d["family"]["clients"][0]["demands"]["47"] = 1
        elif change == "fact":
            d["study"]["worlds"][1]["facts"].pop()
        elif change == "wrap":
            d["runs"][0]["wrapper"] = False
        elif change == "count":
            row["regressed"]["count"] -= 1
        elif change == "when":
            row["regressed"]["when"] = "@1"
        elif change == "minimum":
            row["regressed"]["minimum"] = ["text"]
        elif change == "parent":
            next(r for r in d["runs"] if r["compiler_parent"] is not None)["compiler_parent"] = 0
        elif change == "replay":
            d["runs"][row["witnesses"][0]["after"]]["requested"] = []
        elif change == "witness-budget":
            d["mode"]["max_witnesses"] = 0
        elif change == "refinement-mode":
            d["mode"]["refine"] = False
        elif change == "unearned-reduction":
            row["witnesses"][0]["reductions"] = 1
        elif change == "unclaimed-replay":
            d = json.loads((out / "unconfirmed/report.json").read_text())
            d["runs"] = deepcopy(report["runs"])
            d["counts"]["cargo_checks"] = report["counts"]["cargo_checks"]
        elif change == "duplicate-pair":
            clone = deepcopy(row["witnesses"][0])
            clone["path"] = "witnesses/0001"
            row["witnesses"].append(clone)
        elif change == "quarantine":
            d["study"]["worlds"][1]["quarantined"] = 1
        try:
            Proof(path, PLAN, d).verify(False)
        except ValueError as exc:
            print("Rejected", change, str(exc), flush=True)
        else:
            raise ValueError("accepted corruption: " + change)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument(
        "--sample", action="store_true", help="add an independent 512-build Cargo sample"
    )
    args = parser.parse_args()
    if args.binary:
        args.out.mkdir(exist_ok=False, parents=True)
    summary = {}
    for mode, (opts, code) in MODES.items():
        folder = args.out / mode
        if args.binary:
            proc = subprocess.run([args.binary, "check", PLAN, "--out", folder, *opts])
            require(proc.returncode == code, "wrong outcome in " + mode)
        summary[mode] = validate(folder, PLAN, bool(args.binary))
        row = json.loads((folder / "report.json").read_text())["comparisons"][0]
        expected = {
            "complete": (SIZE * 3 // 4, SIZE // 4, 0, 0),
            "limited": (SIZE // 2, 0, SIZE // 2, 0),
            "unconfirmed": (SIZE * 3 // 4, 0, SIZE // 4, SIZE // 4),
            "exhausted": (0, 0, SIZE, 0),
        }[mode]
        require(
            tuple(row[k]["count"] for k in ("retained", "regressed", "unresolved", "unconfirmed"))
            == expected
            and row["support"]["count"] == SIZE
            and not row["still_failing"]["count"]
            and not row["repaired"]["count"],
            "unexpected region sizes",
        )
        if mode == "complete":
            require(
                row["regressed"]["when"] == "(std && text)"
                and row["regressed"]["minimum"] == ["std", "text"]
                and summary[mode]["witnesses"] == 1,
                "unexpected break condition",
            )
        summary[mode]["report_sha256"] = hashlib.sha256(
            (folder / "report.json").read_bytes()
        ).hexdigest()
    adversarial(args.out)
    sample = args.out / "sample.json"
    if args.sample:
        require(args.binary, "sample needs a fresh run")
        with tempfile.TemporaryDirectory(prefix="branchline-wide-") as tmp:
            observations = ordinary(Path(tmp).resolve())
        sample.write_text(json.dumps(observations, indent=2) + "\n")
    if sample.is_file():
        summary["control"] = verify_sample(args.out, json.loads(sample.read_text()))
    summary["plan_sha256"] = hashlib.sha256(PLAN.read_bytes()).hexdigest()
    file = args.out / "summary.json"
    if args.binary:
        file.write_text(json.dumps(summary, indent=2) + "\n")
    else:
        require(json.loads(file.read_text()) == summary, "stale wide-family evidence")
    print("WIDE_RESULT", json.dumps(summary, separators=(",", ":")))


if __name__ == "__main__":
    main()
