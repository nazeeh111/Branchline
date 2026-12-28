#!/usr/bin/env python3
"""Reconstruct the chronology and test each observation against the recorded client."""

import hashlib
import json
from collections import Counter

from check import HERE, HISTORY, inspect, read, require

ROOT = HERE / "results"


def table():
    lines = [
        "# First observed transitions",
        "",
        "Each interval starts with a passing client. The next release fails with E0308. Counts include all numbered releases in the interval, including four yanked archives.",
        "",
        "| Library | Versions | Clients | Last pass | First failure | Failed original builds | Audits |",
        "|---|---:|---:|---|---|---:|---:|",
    ]
    totals = Counter()
    hashes = read(HERE / "runs.json")["case_sha256"]
    require(
        set(hashes) == set(HISTORY) == {p.name for p in ROOT.iterdir()}, "wrong library inventory"
    )
    for name, versions in HISTORY.items():
        root = ROOT / name
        keys = ("plan.json", "warnings.json", "check/report.json", "receipt.json")
        data = json.dumps({k: (root / k).read_text() for k in keys}, separators=(",", ":")).encode()
        require(hashlib.sha256(data).hexdigest() == hashes[name], "historical records changed")
        row = inspect(name, root)
        require(row == read(root / "receipt.json"), "wrong chronology")
        changes = []
        for client in row["clients"]:
            (event,) = client["transitions"]
            require(
                event["change"] == "regressed" and client["warnings"] == ["noop_method_call"],
                "change no longer has the recorded single transition and warning",
            )
            changes.append(event)
        require(all(c == changes[0] for c in changes), "symbols change at different releases")
        b, a = changes[0]["before"], changes[0]["after"]
        n = len(row["clients"])
        count = len(versions)
        totals.update(
            releases=count,
            yanked=sum(v["yanked"] for v in versions),
            clients=n,
            failures=row["failures"],
            audits=row["audits"],
            controls=row["edits_checked"],
        )
        lines.append(
            f"| [{name}](results/{name}/receipt.json) | {count} | {n} | {b} | {a} | {row['failures']} / {count * n} | {row['audits']} |"
        )
    require(
        totals
        == Counter(releases=111, yanked=4, clients=17, failures=169, audits=664, controls=332),
        "changed history totals",
    )
    lines.extend(
        [
            "",
            "All 332 uses of the direct reference passed. Each original baseline emitted the `noop_method_call` lint. [Protocol and interpretation](README.md).",
        ]
    )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    require((HERE / "RESULTS.md").read_text() == table(), "stale history table")
    print(
        "Verified 111 releases, 17 client histories, 664 audits and 169 regressions relative to the original baselines"
    )
