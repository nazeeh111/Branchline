"""Match rustc self-profile events to complete definition paths in the same invocation."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from project_owners import functions
from replay import require


def samples(folder, records):
    from profile import events

    files = list(folder.glob("*.mm_profdata"))
    require(len(files) == 1 and not files[0].is_symlink(), "expected one measureme file")
    names = {}
    for line in (folder / "owner-keys.tsv").read_text().splitlines():
        key, path = line.split("\t")
        require(key in records and key not in names, "unrecognized key")
        names[key] = path
    require(
        set(names) == set(records) and len(set(names.values())) == len(names),
        "incomplete or ambiguous definition path table",
    )
    counts = Counter()
    for kind, event in events(files[0]):
        query, sep, path = event.partition("\x1e")
        if kind not in ("Query", "IncrementalLoadResult") or query not in (
            "typeck",
            "mir_borrowck",
        ):
            continue
        if not sep or "<unmapped>" in path:
            continue
        counts[path, query, kind] += 1
    result = {}
    for key, path in names.items():
        rows = [
            counts[path, q, kind]
            for q in ("typeck", "mir_borrowck")
            for kind in ("Query", "IncrementalLoadResult")
        ]
        if rows != ([0, 1, 1, 0] if records[key]["loaded"] else [1, 0, 1, 0]):
            nearby = [
                (p, k)
                for (p, q, k), n in counts.items()
                if q == "typeck" and p.endswith(path.split("::")[-1])
            ][:3]
            raise ValueError(
                f"self-profile disagrees at {path} {rows}, loaded={records[key]['loaded']}, nearby={nearby!r}, examples={list(counts)[:3]!r}"
            )
        result[key] = [path, *rows]
    return dict(sha256=hashlib.sha256(files[0].read_bytes()).hexdigest(), events=result)


def verify(folder, report, *, collect=False):
    import re

    receipt = folder / "owner-events.json"
    require(
        report["mode"]["trace_projects"] and report["mode"]["profile_queries"],
        "self-profile evidence requires project tracing",
    )
    if collect:
        data = {}
    else:
        require(
            receipt.is_file()
            and not receipt.is_symlink()
            and receipt.stat().st_size < 128 * 1024 * 1024,
            "missing or oversize self-profile evidence",
        )
        data = json.loads(receipt.read_text())
    units = set()
    profiled = loads = 0
    for run in report["runs"]:
        if not run.get("project_unit") or run["status"] != "pass":
            continue
        i = str(run["id"])
        units.add(i)
        records, _ = functions(folder / "project-owners" / (i + ".tsv"))
        if collect:
            data[i] = samples(folder / "profiles" / i, records)
        require(
            i in data and re.fullmatch(r"[0-9a-f]{64}", data[i]["sha256"]),
            "missing raw profile identifier",
        )
        entries = data[i]["events"]
        require(set(entries) == set(records), "self-profile key inventory drift")
        paths = set()
        for key, record in records.items():
            path, *counts = entries[key]
            require(
                path not in paths
                and path.startswith(run["project_unit"]["name"] + "::")
                and len(path) <= 32768
                and not any(c in path for c in ("/", "\\", "\n", "\t", "\r"))
                and path.split("::")[-1].split("[", 1)[0].encode("unicode_escape").decode()
                == record["name"],
                f"mismatched self-profile definition {path}",
            )
            paths.add(path)
            require(
                all(type(x) is int for x in counts)
                and counts == ([0, 1, 1, 0] if record["loaded"] else [1, 0, 1, 0]),
                "query event disagrees with observed provider or cache",
            )
            profiled += 1
            loads += counts[1]
    require(set(data) == units, "unexpected self-profile evidence")
    if collect:
        with receipt.open("x") as fp:
            print(json.dumps(data, sort_keys=True, separators=(",", ":")), file=fp)
    return dict(profiled=profiled, profiled_loads=loads)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument(
        "--collect",
        action="store_true",
        help="read raw measureme events and publish a new compact table",
    )
    args = parser.parse_args()
    print(
        verify(
            args.report, json.loads((args.report / "report.json").read_text()), collect=args.collect
        )
    )
