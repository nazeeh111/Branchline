#!/usr/bin/env python3
"""Check the multi-client pulse demonstration with a second source of evidence."""

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation"))
from profile import summarize  # noqa: E402


def check(directory):
    report = json.loads((directory / "report.json").read_text())
    counts = report["counts"]
    assert report["mode"]["native_driver"] and report["mode"]["audit"]
    assert counts["regressions"] == 3 and counts["classified"] == counts["audit_checks"] == 120
    assert report["study"]["disagreements"] == counts["unresolved_comparisons"] == 0
    totals = Counter()
    event_rows = []
    profiles = {p["run"]: p for p in summarize(directory)}
    for run in report["runs"]:
        if not run["wrapper"]:
            continue
        profile = profiles[run["id"]]
        observed = Counter()
        tracked = []
        for event in profile["queries"]:
            if event["query"] in ("typeck", "typeck_root", "mir_borrowck", "mir_borrowck_root"):
                observed[event["event"] + "/" + event["query"]] += event["count"]
                tracked.append(event)
        event_rows.append(
            dict(
                run=run["id"],
                counts=dict(sorted(observed.items())),
                warm=profile["warm"],
                items=tracked,
            )
        )
        reads = run.get("compiler_reads")
        if run["status"] != "pass":
            assert not reads
            continue
        assert reads and all(r["typed_nodes"] > 0 for r in reads)
        queries = {r["query"] for r in reads}
        shared = sum(r["shared"] for r in reads)
        assert shared == len(reads) - len(queries)
        totals["reads"] += len(reads)
        totals["owners"] += len(queries)
        totals["shared"] += shared
        totals["method resolutions"] += sum(bool(r["resolutions"]) for r in reads)
        totals.update(observed)
        if not report["mode"]["incremental"]:
            assert sum(observed[k] for k in ["Query/typeck", "Query/typeck_root"]) == len(
                queries
            ), observed
    assert totals["shared"] > 0 and totals["method resolutions"] > 0
    out = dict(totals=dict(sorted(totals.items())), runs=event_rows)
    (directory / "events.json").write_text(json.dumps(out, indent=2) + "\n")
    print(f"### {directory.name} mode\n")
    print(
        "Across successful batches only, the driver issued "
        f"{totals['reads']} guarded reads to {totals['owners']} compiler owners. "
        f"{totals['shared']} repeated reads returned the same type and borrow-check allocations.\n"
    )
    for key, n in sorted(totals.items()):
        print(f"- {key} = {n}")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
