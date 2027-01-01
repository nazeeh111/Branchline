#!/usr/bin/env python3
"""Reject incomplete evidence using fresh, private copies of report data."""

import argparse
import copy
from pathlib import Path

from verify import require

from preflight import check_record, read, row_data, verify_search


def rejected(name, fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError(name + " accepted")


def audit(folder):
    joint = folder / "joint"
    d = read(joint / "preflight.json")
    r = read(joint / "check/report.json")
    row_data(d, r)
    basis, chosen = verify_search(joint, d, r, False)
    check_record(d, r, chosen)
    require(len(basis) == 3 and len(chosen) == 2, "unexpected fixture")

    def check(data):
        row_data(data, r)
        _, selection = verify_search(joint, data, r, False)
        check_record(data, r, selection)

    x = copy.deepcopy(d)
    x["comparisons"].pop()
    rejected("omitted passing client", lambda: check(x))
    x = copy.deepcopy(d)
    x["comparisons"][1]["observation"]["errors"][0]["message"] = "unrelated error"
    rejected("substituted displayed error", lambda: check(x))
    x = copy.deepcopy(d)
    x["combined"]["goals"].pop()
    rejected("omitted rollback control", lambda: check(x))
    x = copy.deepcopy(d)
    x["combined"]["runs"][-1]["dependency_edge"] = None
    rejected("missing direct dependency", lambda: check(x))
    x = copy.deepcopy(d)
    next(run for run in x["combined"]["runs"] if len(run["diagnostics"]) > 1)["diagnostics"].pop()
    rejected("lost secondary failure", lambda: check(x))
    x = copy.deepcopy(d)
    x["combined"]["runs"][0]["resolved"].append("wrong")
    rejected("different artifact features", lambda: check(x))
    x = copy.deepcopy(d)
    x["combined"]["goals"][0]["lock"] += "\n"
    rejected("altered lock", lambda: check(x))
    x = copy.deepcopy(d)
    x["search"]["basis"][0]["hunk"]["after"]["start"] += 1
    rejected("shifted edit", lambda: check(x))
    x = copy.deepcopy(d)
    x["search"]["attempts"].pop()
    rejected("dropped failed subset", lambda: check(x))
    x = copy.deepcopy(d)
    x["search"]["attempts"][-1]["edits"] = x["search"]["attempts"][-2]["edits"]
    rejected("duplicate subset", lambda: check(x))
    x = copy.deepcopy(d)
    x["search"]["runs"][x["search"]["attempts"][-1]["blocker"]]["status"] = "unknown"
    rejected("unresolved subset as negative proof", lambda: check(x))
    x = copy.deepcopy(d)
    x["search"]["attempts"][0]["trials"].pop()
    rejected("partial pass", lambda: check(x))
    x = copy.deepcopy(d)
    x["search"]["goals"][-1]["mask"] ^= 1
    rejected("wrong feature request", lambda: check(x))
    for name in ["limited", "veto"]:
        p = folder / name
        x = read(p / "preflight.json")
        y = read(p / "check/report.json")
        verify_search(p, x, y, False)
        if name == "limited":
            x["combined"]["minimal"] = True
            rejected("budget-limited minimality", lambda: verify_search(p, x, y, False))
        else:
            conflict = x["search"]["conflict"]
            conflict["relaxations"][0]["edits"] = conflict["relaxations"][1]["edits"]
            rejected("false compatible remainder", lambda: verify_search(p, x, y, False))
            conflict["clients"].pop()
            rejected("dropped incompatible client", lambda: verify_search(p, x, y, False))
    print("Rejected incomplete or altered approval, rollback and conflict evidence")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", type=Path)
    audit(parser.parse_args().projects.resolve())
