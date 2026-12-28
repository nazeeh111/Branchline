#!/usr/bin/env python3
"""Validate the development rerun and mutation-test its linked negative controls."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from dependencies import HERE
from followup import CASES_TO_REPEAT, inspect
from replay import check_derive, require
from study import read, save
from summary import original
from verify import validate

ROOT = HERE / "interventions"


def rejects(document):
    with TemporaryDirectory(prefix="bl-derive-test-") as tmp:
        root = Path(tmp)
        save(root / "report.json", document)
        try:
            validate(root, [], False)
        except (ValueError, KeyError, IndexError, TypeError):
            return
        raise ValueError("modified intervention evidence accepted")


def check():
    hashes = read(HERE / "interventions.json")["case_sha256"]
    require(set(hashes) == set(CASES_TO_REPEAT) == {p.name for p in ROOT.iterdir()}, "wrong cases")
    verified = before = joint = linked = 0
    for name in CASES_TO_REPEAT:
        folder = ROOT / name
        require(original(folder) == hashes[name], "follow-up archive hash mismatch")
        row = inspect(name, folder)
        require(row == read(folder / "receipt.json"), "inconsistent developer receipt")
        if name == "typenum":
            require(row["probes"] == 0, "unexpected typenum probe")
        before += row["previously_verified"]
        verified += row["verified"]
        joint += row["joint"]
        linked += sum(
            " together with " in edit["operation"] for w in row["edits"] for edit in w["verified"]
        )
    require((before, verified, joint, linked) == (2, 17, 1, 5), "unexpected intervention count")
    data = read(ROOT / "bstr/check/report.json")
    with TemporaryDirectory(prefix="bl-valid-edit-") as tmp:
        clean = Path(tmp)
        save(clean / "report.json", data)
        validate(clean, [], False)
    for kind in (
        "missing",
        "alias",
        "wrong-control",
        "wrong-client",
        "overlap",
        "empty",
        "blocked",
        "text",
    ):
        altered = deepcopy(data)
        cause = next(
            c
            for row in altered["comparisons"]
            for w in row["witnesses"]
            for c in w["causes"]
            if c.get("linked")
        )
        group = cause["linked"]
        run = altered["runs"][group["control"]]
        if kind == "missing":
            del cause["linked"]
        elif kind == "alias":
            group["control"] = cause["control"]
        elif kind == "wrong-control":
            run["status"] = "pass"
        elif kind == "wrong-client":
            run["client"] += 1
        elif kind == "overlap":
            group["sites"][0]["range"] = cause["candidate_range"]
        elif kind == "empty":
            group["sites"].clear()
        elif kind == "blocked":
            group["blocked"] = group["control"]
        else:
            cause["edit"] += "x"
        rejects(altered)
    for bad in (
        b"#[derive(Clone, Debug)]",
        b", Copy, Clone",
        b"Clone",
        b"#[derive(Clone)] struct X;",
    ):
        try:
            check_derive(bad, "remove derived Clone for X")
        except ValueError:
            continue
        raise ValueError("extra deletion accepted")
    print(
        "Verified 17 interventions and the typenum recheck. Rejected eight changed reports and four invalid deletions."
    )


if __name__ == "__main__":
    check()
