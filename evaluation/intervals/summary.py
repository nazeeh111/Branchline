#!/usr/bin/env python3
"""Recompute the inference history table and compare the CLI with all 121 releases."""

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path

from recheck import HERE, VERSIONS, inspect, read, require

ROOT = HERE / "results"


def verify(binary=None):
    hashes = read(HERE / "runs.json")["case_sha256"]
    require(
        set(hashes) == set(VERSIONS) == {p.name for p in ROOT.iterdir()},
        "incomplete interval inventory",
    )
    total = Counter()
    lines = [
        "# First failing releases",
        "",
        "The inferred and explicit versions of each program ran on every numbered release in the study interval. The table counts the inferred version only in the failure column. A source edit is credited only after an independent replay at the adjacent boundary.",
        "",
        "| Library | Versions | Clients | Last pass | First failure | Failing inferred | Unresolved builds | Verified edits |",
        "|---|---:|---:|---|---|---:|---:|---:|",
    ]
    for name in VERSIONS:
        folder = ROOT / name
        assets = {
            p.relative_to(folder).as_posix(): p.read_text()
            for p in sorted(folder.rglob("*"))
            if p.is_file()
        }
        raw = json.dumps(assets, separators=(",", ":")).encode()
        require(hashlib.sha256(raw).hexdigest() == hashes[name], f"changed records for {name}")
        row = inspect(name, folder)
        require(row == read(folder / "receipt.json"), "incorrect receipt")
        if binary:
            history = json.loads(
                subprocess.check_output([binary, "history", folder / "check", "--json"])
            )
            require(history == read(folder / "history.json"), f"changed CLI timeline for {name}")
        clients = row["clients"]
        verified = sum(bool(c["causes"]) for c in clients)
        require(all(len(c["changes"]) == 1 for c in clients), "not a single boundary")
        changes = {tuple(c["changes"][0]) for c in clients}
        require(
            len(changes) == 1 and next(iter(changes))[2] == "regressed", "different first breaks"
        )
        start, end, _ = changes.pop()
        n = row["versions"]
        count = len(clients)
        total.update(
            versions=n,
            clients=count,
            edits=verified,
            unresolved=row["unresolved"],
            audits=row["audits"],
            failures=row["failures"],
        )
        lines.append(
            f"| [{name}](results/{name}/receipt.json) | {n} | {count} | {start} | {end} | {row['failures']} | {row['unresolved']} | {verified} |"
        )
    require(
        total == Counter(versions=121, clients=11, edits=6, unresolved=2, audits=466, failures=137),
        "wrong denominator",
    )
    lines.extend(
        [
            "",
            "All 232 explicit variants that reached the consumer compiled. One inferred and one explicit build were blocked before consumer compilation. The [study notes](README.md) explain the gap, separate registry checks and limits of this result.",
        ]
    )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--binary", type=Path)
    args = p.parse_args()
    require((HERE / "RESULTS.md").read_text() == verify(args.binary), "changed interval table")
    print("Verified 121 versions, 466 Cargo audits, 137 failures and two unresolved configurations")
