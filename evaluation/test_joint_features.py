#!/usr/bin/env python3
"""Exercise a real Serde derive whose field also needs reference-counted serialization."""

import argparse
import json
import shutil
import tempfile
from copy import deepcopy
from pathlib import Path

from test_evidence import mutated, trial
from verify import require, validate

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/feature-loss"


def run(binary, tmp):
    base = tmp / "family"
    shutil.copytree(EXAMPLE, base)
    p = base / "original/Cargo.toml"
    p.write_text(p.read_text().replace('["derive"]', '["derive", "rc"]'))
    source = base / "consumer/src/lib.rs"
    source.write_text("""#[derive(serde::Serialize)]
pub struct Job {
    pub label: std::rc::Rc<str>,
}
""")
    plan = json.loads((base / "plan.json").read_text())
    plan["features"] = []
    for r in [*plan["revisions"], plan["consumers"][0]["project"]]:
        r["path"] = str(base / r["path"])
    snapshot = {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}
    # Two main builds plus two ordinary replays leave too little room for a proof.
    _, limited = trial(binary, tmp, plan, "limited", 1, "--repair", "--max-checks", "5")
    (pending,) = limited["comparisons"][0]["witnesses"]
    require("feature_repair" not in pending and pending["repair_note"], "unverified budget result")
    folder, doc = trial(binary, tmp, plan, "together", 1, "--repair")
    (w,) = doc["comparisons"][0]["witnesses"]
    proof = w["feature_repair"]
    require(
        proof["request"]["features"] == ["derive", "rc"] and len(proof["omissions"]) == 2,
        "expected a joint derive and rc repair",
    )
    validate(folder, [], True, edits=True)
    for key, value, reason in (
        ("omissions", [], "proof identity"),
        ("omissions", list(reversed(proof["omissions"])), "changed inputs"),
        ("reactivated", ["fictitious 1.0.0"], "reactivated package"),
    ):
        bad = deepcopy(doc)
        bad["comparisons"][0]["witnesses"][0]["feature_repair"][key] = value
        mutated(folder, bad, reason)
    require(
        snapshot == {p: p.read_bytes() for p in base.rglob("*") if p.is_file()},
        "the feature intervention changed the user's files",
    )
    print("Verified two indispensable requests, a budget stop and three rejected changes")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="bl-two-features-") as tmp:
        run(args.binary.resolve(), Path(tmp))
