#!/usr/bin/env python3
"""Offline, complete ledger of the original held-out trial."""

from collections import Counter

from dependencies import CASES, HERE, PAIRS, check_lock
from replay import require
from study import examine, read

ROOT = HERE / "results"
HEADERS = [
    "Library",
    "Releases",
    "Generated",
    "Regressed",
    "Other outcomes",
    "Verified causes",
    "API lint",
]


def original(folder):
    import hashlib
    import json

    files = {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }
    return hashlib.sha256(json.dumps(files, separators=(",", ":")).encode()).hexdigest()


def inspect(root):
    hashes = read(HERE / "runs.json")["case_sha256"]
    require(
        list(hashes) == CASES and {p.name for p in root.iterdir()} == set(CASES),
        "missing or extra case",
    )
    rows = []
    stats = Counter()
    for name in CASES:
        folder = root / name
        require(original(folder) == hashes[name], f"record drift for {name}")
        check_lock(name, (HERE / "locks" / (name + ".lock")).read_text())
        row = examine(name, folder)
        require(row == read(folder / "receipt.json"), "wrong evidence summary")
        stats[row["outcome"]] += 1
        stats.update(
            probes=row["probes"],
            audits=row.get("audits", 0),
            skips=row.get("skipped", 0),
            disagreements=row.get("disagreements", 0),
        )
        if row["outcome"] == "checked":
            require(not row["partial"] and row["audits"] == row["probes"] * 2, "incomplete check")
            stats.update(row["comparisons"])
            if row["findings"]:
                stats["affected"] += 1
                stats["clean_api"] += int(row["api"]["exit"] == 0)
                stats["clean_api_witnesses"] += len(row["findings"]) * int(row["api"]["exit"] == 0)
        for w in row["findings"]:
            require(
                w["minimal"] and w["origin"]["rule"] == "reference-clone" and w["code"] == "E0308",
                "changed witness class",
            )
            stats["attributed"] += int(bool(w["causes"]))
        rows.append(row)
    require(
        stats
        == Counter(
            untested=48,
            unresolved=1,
            checked=10,
            probes=21,
            regressed=17,
            retained=3,
            still_failing=1,
            audits=42,
            affected=7,
            clean_api=5,
            clean_api_witnesses=15,
            attributed=2,
        ),
        "held-out outcome drift",
    )
    return rows, stats


def markdown(rows):
    lines = [
        "# Every selected library",
        "",
        "The release pair uses default features on Linux. A dash means the operation was not performed. An untested pair supplied no proposed Rust client. An unresolved pair failed during discovery.",
        "",
        "| " + " | ".join(HEADERS) + " |",
        "|---|---|---:|---:|---|---:|---|",
    ]
    for r in rows:
        name = r["crate"]
        c = r.get("comparisons", {})
        total = len(r["findings"])
        count = str(total) if c else "—"
        others = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in c.items() if k != "regressed")
        if not c:
            others = r["outcome"]
        verified = str(sum(bool(w["causes"]) for w in r["findings"])) if total else "—"
        api = "—"
        if total:
            api = "passed" if r["api"]["exit"] == 0 else "flagged"
            api = f"[{api}](results/{name}/api.json)"
        label = f"[{name}](results/{name}/receipt.json)"
        lines.append(
            f"| {label} | {' → '.join(r['versions'])} | {r['probes']} | {count} | {others or '—'} | {verified} | {api} |"
        )
    lines.extend(["", "## Packages with no eligible pair", ""])
    for name, endpoints in PAIRS.items():
        if len(endpoints) < 2:
            reason = (
                f"only {endpoints[0]['version']} in the selected range"
                if endpoints
                else "no qualifying release"
            )
            lines.append(f"- {name} had {reason}.")
    return "\n".join(lines) + "\n"


def check():
    rows, stats = inspect(ROOT)
    require((HERE / "RESULTS.md").read_text() == markdown(rows), "different printed results")
    print(
        "Verified all 59 held-out records,",
        stats["audits"],
        "audits,",
        stats["regressed"],
        "regressions",
    )


if __name__ == "__main__":
    check()
