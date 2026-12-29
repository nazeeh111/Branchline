#!/usr/bin/env python3
"""Recompute the distinguishing-suite ledger and check the intervention follow-up offline."""

import hashlib
import re
from pathlib import Path

from replay import require
from separation import check_answer, columns, family, read

HERE = Path(__file__).resolve().parent


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check_selection():
    root = HERE / "results/separation"
    hashes = read(root / "receipt.json")["records"]
    require(
        hashes.keys() == {"suite.json", "checks.json", "summary.json"}
        and all(digest(root / file) == h for file, h in hashes.items()),
        "selected test record drift",
    )
    suite = read(root / "suite.json")
    checks = read(root / "checks.json")
    reference = family()
    smaller = check_answer(suite, columns())
    require(len(checks) == 68 and smaller == 5489, "missing tests")
    by_id = {p["id"]: p["body"] for p in reference["probes"]}
    # Express each active body set explicitly, without reading Branchline guards.
    expected = {
        4: (["always", "own"], "E0382"),
        8: (["always", "encode"], "E0308"),
        3: (["always", "read"], "E0308"),
        25: (["always", "encode", "archive"], "E0425"),
    }
    require({t["mask"] for t in suite["tests"]} == expected.keys(), "wrong representatives")
    for i, test in enumerate(suite["tests"]):
        active, code = expected[test["mask"]]
        source = "\n".join(
            f"pub fn probe_{k}() {{\n{by_id[name]}\n}}\n" for k, name in enumerate(active)
        )
        sha = hashlib.sha256(source.encode()).hexdigest()
        for j, name in enumerate(suite["revisions"]):
            state = test["outcomes"][j]
            require(
                checks[17 * i + j]
                == dict(
                    test=i,
                    version=name,
                    source=sha,
                    verdict=state,
                    features=["compact"] if test["mask"] & 1 else [],
                    codes=[code] if state == "fail" else [],
                ),
                "original client, Cargo flags or diagnostic changed",
            )
    require(
        read(root / "summary.json")
        == dict(
            checks=68,
            failed=32,
            pairs=135,
            selected=4,
            smaller_subsets=smaller,
            tests=suite["tests"],
        )
        and sum(c["verdict"] == "fail" for c in checks) == 32,
        "selection summary drift",
    )
    print("Verified 135 distinct pair outcomes, 68 build receipts and all 5,489 smaller subsets.")


def check_interventions():
    root = HERE / "intervals/impl-sets"
    index = read(root / "receipt.json")
    results = read(root / "results.json")
    require(
        digest(root / "results.json") == index["records_sha256"]
        and len(results) == 6
        and set(index["artifacts"]) == {"impl-" + name for name in results},
        "intervention archive identity changed",
    )
    singles = groups = restores = audits = 0
    for name, info in results.items():
        prior = read(HERE / "intervals/results" / name / "receipt.json")
        evidence = {c["id"]: c for c in prior["clients"]}
        require(
            len(info["clients"]) == len(evidence) == info["confirmed"]
            and info["audits"] == 4 * info["confirmed"]
            and info["package"] == name,
            "case missing",
        )
        audits += info["audits"]
        for c in info["clients"]:
            before = evidence.pop(c["client"])
            require(
                c["code"] == before["diagnostic"] and re.fullmatch("[a-f0-9]{64}", c["sha256"]),
                "compiler code or receipt drift",
            )
            if before["causes"]:
                (control,) = before["causes"]
                require(
                    control["file"] == c["source"]
                    and control["line"] == c["single"]
                    and not c["jointly_removed"]
                    and not c["restored"],
                    "changed single attribution",
                )
                singles += 1
            else:
                removed, kept = c["jointly_removed"], c["restored"]
                require(
                    c["single"] is None
                    and len(removed) > 1
                    and kept
                    and removed == sorted(set(removed))
                    and kept == sorted(set(kept))
                    and set(kept) <= set(removed),
                    "invalid group or restoration",
                )
                groups += 1
                restores += len(kept)
    require((singles, groups, restores, audits) == (6, 5, 10, 44), "incorrect intervention totals")
    print("Verified six single edits and five group records with ten individual reproductions.")


def check_values():
    records = read(HERE / "results/query-values/results.json")
    samples = records["control"]
    require(
        [(r["step"], r["item"]) for r in samples] == [(i, j) for i in range(5) for j in range(2)],
        "incomplete control",
    )
    for q in range(2):
        control = samples[q::2]
        require(
            len({r["key"] for r in control}) == 1
            and len({r["borrowck"] for r in control}) == 1
            and [r["loaded"] for r in control]
            == ([False, True, False, False, False] if q == 0 else [False] + [True] * 4)
            and [r["typeck"] == control[0]["typeck"] for r in control]
            == [not (q == 0 and i == 3) for i in range(5)]
            and [r["color"] for r in control]
            == (
                ["unmarked", "green", "green", "red", "red"]
                if q == 0
                else ["unmarked"] + ["green"] * 4
            ),
            "result fingerprints or detector changed",
        )
    expected = {
        "pulse": (36, 0, [[4, 20], [12]]),
        "once_cell": (8, 0, [[2, 2], [4]]),
        "pulse-broken": (291, 3, [[15], [24], [96], [36], [120]]),
    }
    require(
        records["cases"].keys() == expected.keys() and len(records["trials"]) == 2,
        "missing result trial",
    )
    for name, (observed, missing, groups) in expected.items():
        row = records["cases"][name]
        require(
            row["observed"] == observed
            and row["missing"] == missing
            and row["groups"] == groups
            and sum(map(sum, groups)) == observed
            and row["typeck"] == sum(map(len, groups))
            and row["mir_borrowck"] == len(groups)
            and re.fullmatch("[0-9a-f]{64}", row["output"]),
            "altered result groups",
        )
    print("Verified the recorded conditional fingerprint counts and ten native control events.")


if __name__ == "__main__":
    check_values()
    check_selection()
    check_interventions()
