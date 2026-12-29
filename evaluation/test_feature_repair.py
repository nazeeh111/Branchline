#!/usr/bin/env python3
"""Check the feature-loss example, corrupt the certificate and prove rejection."""

import argparse
import json
import shutil
import tempfile
from copy import deepcopy
from pathlib import Path

from test_evidence import mutated, reject
from verify import require, validate


def test(source):
    validate(source, [], False)
    with tempfile.TemporaryDirectory(prefix="bl-rejections-") as tmp:
        folder = Path(tmp) / "copy"
        shutil.copytree(source, folder)
        raw = json.loads((folder / "report.json").read_text())
        (row,) = raw["comparisons"]
        (w,) = row["witnesses"]
        proof = w["feature_repair"]
        require(
            row["regressed"]["count"] == 1
            and row["retained"]["count"] == 7
            and not row["unresolved"]["count"]
            and w["features"] == ["wire"]
            and proof["request"]
            == {"package": "serde", "version": "1.0.228", "features": ["derive"]},
            "wrong example verdict",
        )
        first, second, third = proof["checks"]
        for rid, field, val, reason in (
            (first, "resolved", ["extra"], "changed inputs"),
            (second, "role", "direct", "changed inputs"),
            (third, "client", 2, "changed inputs"),
            (third, "project_features", raw["runs"][first]["project_features"], "changed inputs"),
            (
                w["before"],
                "project_features",
                raw["runs"][w["after"]]["project_features"],
                "feature was not lost",
            ),
        ):
            tamper = deepcopy(raw)
            tamper["runs"][rid][field] = val
            mutated(folder, tamper, reason)
        for field, value, reason in (
            ("checks", [first, first, third], "proof identity"),
            ("request", dict(proof["request"], features=["std"]), "feature was not lost"),
            ("request", dict(proof["request"], version="1.0.0"), "missing or changed dependency"),
        ):
            tamper = deepcopy(raw)
            edit = tamper["comparisons"][0]["witnesses"][0]["feature_repair"]
            edit[field] = value
            mutated(folder, tamper, reason)
        dest = folder / w["path"] / "feature-after"
        for name, old, new, reason in (
            ("src/lib.rs", "", 'compile_error!("different source");', "changed source"),
            ("Cargo.toml", '["derive"]', '["derive", "rc"]', "did more than"),
            (
                "Cargo.lock",
                'version = "1.0.228"',
                'version = "1.0.100"',
                "changed a locked package",
            ),
        ):
            p = dest / name
            original = p.read_text()
            require(old in original, "unexpected fixture text")
            try:
                p.write_text(original.replace(old, new, 1))
                reject(reason, lambda: validate(folder, [], False))
            finally:
                p.write_text(original)
        validate(folder, [], False)
        print("Recovered the intact feature request after 11 rejected corruptions")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    test(parser.parse_args().report)
