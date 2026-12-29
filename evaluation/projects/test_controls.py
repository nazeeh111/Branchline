#!/usr/bin/env python3
"""Negative controls over the real first-trial Cargo records. No builds or file changes."""

import argparse
import copy
from pathlib import Path

from check import CASES, control, read


def reject(case, mapping, arm, rows, change, message):
    records = copy.deepcopy(rows)
    graph = copy.deepcopy(mapping)
    change(graph, records)
    try:
        control(case, arm, graph, records)
    except ValueError as e:
        if message in str(e):
            return
        raise
    raise AssertionError("accepted corruption: " + message)


def check_arm(case, mapping, arm, rows):
    control(case, arm, mapping, rows)

    def check(change, msg):
        reject(case, mapping, arm, rows, change, msg)

    check(lambda g, r: r.pop(), "revision")
    check(lambda g, r: r[0].pop(), "control calls")
    check(lambda g, r: r[0][0]["builds"].pop(), "missing build")
    check(lambda g, r: r[0][0]["schedule"][0].remove("--locked"), "unexpected check")
    check(lambda g, r: r[0][0]["schedule"][0].extend(["--features", "unlisted"]), "invalid flag")
    check(lambda g, r: r[0][0].update(exit=1), "exit mismatch")
    check(lambda g, r: r[0][0].update(cpu=-1), "duration")
    check(lambda g, r: g[0]["trees"].pop(), "incomplete Cargo feature graph")
    check(lambda g, r: g[0]["trees"][0].pop(), "normal dependency")
    check(lambda g, r: g[0].update(lockfile=g[1]["lockfile"]), "path dependency")

    def modify(role, field, value):
        def change(g, r):
            event = next(e for e in r[0][0]["builds"][0]["events"] if e["role"] == role)
            event[field] = value

        return change

    check(modify("root", "features", ["unknown"]), "wrong features")
    check(modify("client", "features", ["unknown"]), "wrong features")
    check(modify("api", "features", ["unknown"]), "API features")
    check(modify("api", "error", "E0001"), "unclassified error")
    if arm == "hack":

        def duplicate(g, r):
            jobs = r[0][0]["schedule"]
            jobs[1] = jobs[0]

        check(duplicate, "duplicate")
    if case["client"] == "prost-reflect":
        check(lambda g, r: r[1][0]["builds"][0].update(success=True), "wrong features")

        def missing(g, r):
            build = r[1][0]["builds"][0]
            build["events"] = [e for e in build["events"] if e["role"] != "client"]

        check(missing, "missing client failure")

        def swap(g, r):
            a, b = [build for call in r[1] for build in call["builds"]][:2]
            a["compiler"] = b["compiler"]

        check(swap, "failed client unit")

        def repeat(g, r):
            a, b = [build for call in r[1] for build in call["builds"]][:2]
            b.update(a)

        check(repeat, "failed client unit")

        def duplicate_key(g, r):
            a, b = [build for call in r[1] for build in call["builds"]][:2]
            a["compiler"]["unit"] = b["compiler"]["unit"]

        check(duplicate_key, "duplicate failed compiler unit")
        check(lambda g, r: r[1][0]["builds"][0].pop("compiler"), "failed client unit")
        check(
            lambda g, r: r[1][0]["builds"][0]["compiler"].update(api="other.rmeta"),
            "failed client unit",
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", choices=CASES)
    p.add_argument("root", type=Path)
    args = p.parse_args()
    mapping = read(args.root / "graph.json")
    records = read(args.root / "trial-0/measurements.json")["arms"]
    for arm in ("hack", "grouped"):
        check_arm(CASES[args.case], mapping, arm, records[arm])
        print(args.case, arm, "rejected all mutations")
