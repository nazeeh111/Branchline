#!/usr/bin/env python3
"""Check the two disjoint inference samples and retain the zero-probe denominator."""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "holdout"))
from summary import original  # noqa: E402
from trial import CASES, NEW, PAIRS, ROOT, read, record, require  # noqa: E402

RESULTS = ROOT / "results"


def inspect():
    hashes = read(ROOT / "runs.json")["case_sha256"]
    require(
        set(hashes) == set(CASES) == {p.name for p in RESULTS.iterdir()}
        and not set(NEW).intersection(PAIRS),
        "incomplete or overlapping inputs",
    )
    totals = {"earlier": Counter(), "additional": Counter()}
    rows = {}
    for name in CASES:
        folder = RESULTS / name
        require(hashes[name] == original(folder), f"{name} archive drift")
        r = record(name, folder)
        require(r == read(folder / "receipt.json"), "wrong receipt")
        t = totals[r["sample"]]
        t[r["status"] + "-pairs"] += 1
        t["probes"] += r["probes"]
        t["audits"] += r.get("audits", 0)
        require(
            not r.get("skipped") and r.get("audits", 0) == 2 * r["probes"], "missing ordinary audit"
        )
        t.update(r.get("comparisons", {}))
        if r["findings"]:
            t["affected"] += 1
            for w in r["findings"]:
                require(
                    w["minimal"] and not w["baseline_warnings"],
                    "nonminimal or warning-producing baseline",
                )
                t["interventions"] += bool(w["causes"])
                t["lint_clean_programs"] += r["api"]["exit"] == 0
        rows[name] = r
    require(
        totals["earlier"]
        == Counter(
            {
                "untested-pairs": 54,
                "checked-pairs": 5,
                "affected": 3,
                "audits": 20,
                "probes": 10,
                "regressed": 6,
                "still_failing": 3,
                "unresolved": 1,
                "interventions": 3,
                "lint_clean_programs": 6,
            }
        ),
        "earlier group changed",
    )
    require(
        totals["additional"]
        == Counter(
            {
                "untested-pairs": 72,
                "checked-pairs": 6,
                "unresolved-pairs": 1,
                "affected": 3,
                "audits": 22,
                "probes": 11,
                "regressed": 4,
                "still_failing": 7,
                "interventions": 2,
                "lint_clean_programs": 1,
            }
        ),
        "new group changed",
    )
    return rows


def table():
    rows = inspect()
    lines = [
        "# Every inference test",
        "",
        "An untested pair produced no proposal from the additional rules. A program already failing in the baseline is never counted as a regression. The API control ran only on pairs with confirmed regressions. The earlier panel and the additional targets are separate samples.",
    ]
    for label, group in (("Additional", NEW), ("Earlier", PAIRS)):
        lines.extend(
            [
                "",
                f"## {label} libraries",
                "",
                "| Package | Pair | Programs | Regressed | Already failing | Unresolved | Source edit verified | API control |",
                "|---|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for name, pair in group.items():
            if len(pair) != 2:
                continue
            r = rows[name]
            c = r.get("comparisons", {})
            a = " → ".join(r["versions"])
            d = [f"[{name}](results/{name}/receipt.json)", a, str(r["probes"])]
            if not c:
                d.extend(["—", "—", "—" if r["status"] == "untested" else "discovery", "—", "—"])
            else:
                d.extend([str(c.get(k, 0)) for k in ("regressed", "still_failing", "unresolved")])
                if r["findings"]:
                    verdict = "passed" if r["api"]["exit"] == 0 else "flagged"
                    d.extend(
                        [
                            str(sum(bool(w["causes"]) for w in r["findings"])),
                            f"[{verdict}](results/{name}/api.json)",
                        ]
                    )
                else:
                    d.extend(["—", "—"])
            lines.append("| " + " | ".join(d) + " |")
        lines.extend(
            [
                "",
                "No eligible pair for "
                + ", ".join(name for name, pair in group.items() if len(pair) != 2)
                + ".",
            ]
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    require((ROOT / "RESULTS.md").read_text() == table(), "wrong table")
    print(
        "Verified 138 pairs, 21 programs and 42 Cargo audits. Ten programs regressed without baseline client warnings."
    )
