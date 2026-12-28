#!/usr/bin/env python3
"""A controlled 16-proposal experiment. Compare ordinary Cargo, native queries and an explicit mutation model."""

import argparse
import json
import subprocess
from collections import Counter
from itertools import product
from pathlib import Path
from profile import summarize

from verify import require, validate

FEATURES = ["compact", "metrics", "borrow", "window", "archive"]
# Visit neighboring edits and reversions as well as the unchanged interface.
ORDER = [n ^ (n >> 1) for n in range(16)]


def source(changes, number):
    derives = "" if changes & 2 else "#[derive(Clone, Copy)]\n"
    count = "u8" if changes & 1 else "u16"
    size = 1 if changes & 4 else 2
    visibility = '#[cfg(not(feature = "compact"))]\n' if changes & 8 else ""
    return f"""// Constructed revision {number}. The four compatibility edits are independent.
pub fn stable(x: u16) -> u16 {{ x.wrapping_add({number}) }}

#[cfg(feature = "compact")]
pub fn count() -> {count} {{ 1 }}
#[cfg(not(feature = "compact"))]
pub fn count() -> u16 {{ 1 }}

{derives}pub struct Token(pub u16);
pub fn take(token: Token) -> u16 {{ token.0 }}

#[cfg(not(feature = "compact"))]
pub fn encode(x: u8) -> [u8; {size}] {{ [x; {size}] }}
#[cfg(feature = "compact")]
pub fn encode(x: u8) -> [u8; 2] {{ [x; 2] }}

{visibility}pub fn historical() -> u16 {{ 42 }}
"""


def family():
    return {
        "schema": 1,
        "package": "series",
        "features": FEATURES,
        "forward": {"compact": "compact"},
        "revisions": [
            dict(id=name, path="cases/" + name)
            for name in ["published", *[f"p{i:02}" for i in ORDER]]
        ],
        "probes": [
            dict(id="always", body="let _: u16 = api::stable(5);"),
            dict(id="read", when="metrics", body="let _: u16 = api::count();"),
            dict(
                id="own",
                when="borrow",
                body="let t = api::Token(9);\napi::take(t);\nlet _: u16 = t.0.wrapping_add(1);",
            ),
            dict(id="encode", when="window", body="let _: [u8; 2] = api::encode(8);"),
            dict(id="archive", when="archive", body="let _ = api::historical();"),
        ],
        "consumers": [
            dict(
                id="collector",
                support="!archive || window",
                probes=["always", "read", "own", "encode", "archive"],
            ),
            dict(id="viewer", support="metrics && !archive", probes=["always", "read", "encode"]),
        ],
    }


def inputs(root, generate):
    plan = family()
    if generate:
        root.mkdir(parents=True, exist_ok=False)
        (root / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    require(json.loads((root / "plan.json").read_text()) == plan, "experiment plan drift")
    for number, revision in enumerate(plan["revisions"]):
        path = root / revision["path"]
        manifest = f'[package]\nname="series"\nversion="0.3.{number}"\nedition="2021"\n[features]\ncompact=[]\n'
        body = source(ORDER[number - 1] if number else 0, number)
        if generate:
            (path / "src").mkdir(parents=True)
            (path / "Cargo.toml").write_text(manifest)
            (path / "src/lib.rs").write_text(body)
        require(
            (path / "Cargo.toml").read_text() == manifest
            and (path / "src/lib.rs").read_text() == body,
            f"source drift in {path.name}",
        )


def expectation():
    """Compute each broken (client, flag pattern) from the four declared mutations."""
    cases = {}
    for n in ORDER:
        bad = set()
        for bits in product([False, True], repeat=5):
            compact, metrics, borrow, window, archive = bits
            common = (n & 1 and compact and metrics) or (n & 4 and not compact and window)
            if (not archive or window) and (
                common or (n & 2 and borrow) or (n & 8 and compact and archive)
            ):
                bad.add(("collector", bits))
            if metrics and not archive and common:
                bad.add(("viewer", bits))
        cases[f"p{n:02}"] = bad
    return cases


def check_sets(report, frontier, expected):
    # Use ordinary Python sets instead of the BDD operations used by the CLI.
    nodes = report["family"]["decision_nodes"]
    got = {name: set() for name in expected}
    for row in report["comparisons"]:
        for bits in product([False, True], repeat=5):
            root = row["regressed"]["root"]
            while root >= 2:
                node = nodes[root - 2]
                root = node["on" if bits[node["var"]] else "off"]
            if root == 1:
                got[row["candidate"]].add((row["client"], bits))
    for name in sorted(expected):
        require(
            got[name] == expected[name],
            f"{name}: unexpected {sorted(got[name] - expected[name])}, missing {sorted(expected[name] - got[name])}",
        )
    require({c["id"] for c in frontier["candidates"]} == set(expected), "missing revision")
    for candidate in frontier["candidates"]:
        name = candidate["id"]
        require(
            not candidate["unresolved"] and candidate["confirmed"] == len(got[name]),
            "incomplete comparison",
        )
        better = {c["candidate"] for c in candidate["strictly_better"]}
        require(
            better == {k for k, v in expected.items() if v < expected[name]},
            "wrong regression-set ordering",
        )
        for proof in candidate["strictly_better"]:
            delta = got[name] - got[proof["candidate"]]
            x = proof["example"]
            bits = tuple(n in x["features"] for n in FEATURES)
            require(
                proof["avoided"] == len(delta) and (x["client"], bits) in delta,
                "incorrect improvement example",
            )


def counters(result, record):
    total = Counter()
    for run in result["runs"]:
        if run["status"] == "pass" and run["wrapper"]:
            total["owners"] += len(run["items"])
            for read in run["compiler_reads"]:
                total["requests"] += 1
                total["shared"] += int(read["shared"])
            for q in record[run["id"]]["queries"]:
                if q["query"] in ("typeck", "typeck_root"):
                    total[q["event"]] += q["count"]
    require(total["owners"] == total["requests"] - total["shared"], "guarded read count drift")
    return {k: total[k] for k in ("owners", "requests", "shared", "Query", "IncrementalLoadResult")}


def run(root, binary, driver, mode, cases):
    output = root / mode
    if binary:
        flags = ["--incremental", "--audit"] if mode == "incremental" else []
        args = [
            binary,
            "check",
            root / "plan.json",
            "--out",
            output,
            "--driver",
            driver,
            "--profile-queries",
            "--max-checks",
            "5000",
            "--max-witnesses",
            "256",
            *flags,
        ]
        status = subprocess.run(args, stdout=subprocess.PIPE, text=True)
        print(status.stdout[-800:], flush=True)
        require(status.returncode == 1, f"expected witness-confirmed breaks in {mode}")
        frontier = json.loads(subprocess.check_output([binary, "frontier", output, "--json"]))
        (output / "frontier.json").write_text(json.dumps(frontier, indent=2) + "\n")
        events = summarize(output)
        (output / "events.json").write_text(json.dumps(events, separators=(",", ":")) + "\n")
    report = json.loads((output / "report.json").read_text())
    verification = validate(output, [], bool(binary))
    require(sum(verification["builds"].values()) == 544, "incorrect total")
    require(
        verification["audits"] == (544 if mode == "incremental" else 0), "unexpected audit coverage"
    )
    require(
        report["mode"]["native_driver"]
        and report["mode"]["incremental"] == (mode == "incremental")
        and not report["study"]["disagreements"]
        and not report["study"]["skipped_audits"],
        "invalid mode or audit",
    )
    frontier = json.loads((output / "frontier.json").read_text())
    check_sets(report, frontier, cases)
    events = {event["run"]: event for event in json.loads((output / "events.json").read_text())}
    observation = counters(report, events)
    print(mode, verification, observation, flush=True)
    return {"observed": observation, "checks": verification}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--driver", type=Path)
    parser.add_argument("--inputs-only", action="store_true")
    args = parser.parse_args()
    if bool(args.binary) != bool(args.driver):
        parser.error("the compiler experiment needs both --binary and --driver")
    inputs(args.out, bool(args.binary) or args.inputs_only)
    if args.inputs_only:
        return
    expected = expectation()
    observations = {
        key: run(args.out, args.binary, args.driver, key, expected)
        for key in ["plain", "incremental"]
    }
    observations["regressions"] = {k: len(v) for k, v in expected.items()}
    path = args.out / "summary.json"
    if args.binary:
        path.write_text(json.dumps(observations, indent=2) + "\n")
    require(json.loads(path.read_text()) == observations, "summary drift")


if __name__ == "__main__":
    main()
