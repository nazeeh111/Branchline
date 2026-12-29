"""Independent parser for native observations of complete client libraries."""

import re
from collections import Counter

from replay import require

HASH = re.compile(r"[0-9a-f]{1,16}-[0-9a-f]{1,16}")
COLORS = {"green", "red", "unmarked"}


def functions(path):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size < 80_000_000,
        "missing or oversize function evidence",
    )
    raw = path.read_bytes()
    lines = raw.decode().splitlines()
    require(
        lines and raw.endswith(b"\n") and lines.pop(0) == "branchline-owners-v1" and lines,
        "wrong function evidence version",
    )
    end, count, expanded, other, truncated = lines.pop().split("\t")
    require(
        end == "T"
        and int(count) == len(lines) <= 8192
        and (int(truncated) == 0 or len(lines) == 8192)
        and all(n.isascii() and n.isdecimal() for n in (count, expanded, other, truncated)),
        "incomplete function inventory",
    )
    records = {}
    loads = green = 0
    for row in lines:
        (
            tag,
            key,
            kind,
            name,
            file,
            line,
            col,
            ty,
            loans,
            calls,
            color,
            loaded,
            bc,
            bc_color,
            bc_disk,
        ) = row.split("\t")
        require(
            tag == "O"
            and key not in records
            and kind in ("fn", "method")
            and name
            and len(name) <= 4096
            and "/" not in file
            and len(file) <= 4096
            and min(int(line), int(col)) >= 1
            and all(HASH.fullmatch(x) for x in (key, ty, loans))
            and (calls, loaded) in {("0", "1"), ("1", "0")}
            and color in COLORS
            and (loaded == "0" or color == "green")
            and bc == "1"
            and bc_color in COLORS
            and bc_disk == "0",
            "invalid native function or contradictory provider state",
        )
        records[key] = dict(
            kind=kind,
            name=name,
            file=file,
            line=int(line),
            column=int(col),
            typeck=ty,
            borrowck=loans,
            color=color,
            loaded=loaded == "1",
            borrowck_color=bc_color,
        )
        loads += int(loaded)
        green += int(color == "green" and calls == "1")
    return records, dict(
        functions=len(records),
        expanded=int(expanded),
        other_bodies=int(other),
        truncated=int(truncated),
        computed=len(records) - loads,
        loaded=loads,
        green_recomputed=green,
        borrowck_computed=len(records),
    )


def check(root, d):
    mode = d["mode"]
    plan = d["family"]["plan"]
    active = mode.get("trace_projects", False)
    require(
        type(mode.get("locality", False)) is bool
        and (not mode.get("locality") or (active and mode["family_cache"])),
        "locality needs shared project queries",
    )
    projects = {i for i, c in enumerate(plan["consumers"]) if c.get("project")}
    require(
        type(active) is bool
        and (not active or (projects and mode["native_driver"] and not mode["direct"])),
        "invalid native project mode",
    )
    folder = root / "project-owners"
    require(not folder.is_symlink(), "symlinked project evidence")
    expected = set()
    lanes, aliases, last = {}, {}, {}
    totals = Counter()
    for i, r in enumerate(d["runs"]):
        unit = r.get("project_unit")
        index = r.get("client")
        selected = active and r["role"] == "direct" and index in projects
        name = (index, r["target"])
        if not selected or r["status"] == "unknown":
            require(unit is None, "unbound native project results")
            if selected:
                last.pop(name, None)
            continue
        require(
            unit
            and r["wrapper"]
            and r["dependency_edge"]
            and not r["items"]
            and r["feature_closure"]
            and unit["features"] == sorted(r["feature_closure"]["resolved"])
            and re.fullmatch(r"lib[^/\\]+-[0-9a-f]+\.rmeta", unit["dependency"])
            and re.fullmatch(r"\w+", unit["name"])
            and r["id"] == i,
            "wrong client feature set or unbound native invocation",
        )
        lane = unit["lane"]
        group = (*name, None if mode["family_cache"] else i)
        require(
            type(lane) is int
            and lane >= 0
            and lanes.setdefault(group, lane) == lane
            and aliases.setdefault(lane, group) == group,
            "invalid client cache partition",
        )
        previous = last.pop(name, None)
        if r["status"] == "fail":
            require(unit["summary"] is None, "failed unit published positive evidence")
            totals["failed"] += 1
            continue
        require(r["status"] == "pass", "invalid project status")
        receipt = folder / f"{i}.tsv"
        expected.add(receipt)
        rows, stats = functions(receipt)
        require(stats == unit["summary"], "native function summary drift")
        totals.update(stats)
        for key, f in rows.items():
            if not f["loaded"]:
                continue
            require(mode["family_cache"], "load without a shared project cache")
            if not previous or key not in previous[0]:
                totals["unpaired"] += 1
                continue
            earlier = previous[1]
            require(
                previous[0][key]["typeck"] == f["typeck"], "adjacent cached fingerprint changed"
            )
            totals["paired"] += 1
            totals["feature_loads"] += int(earlier["project_unit"]["features"] != unit["features"])
            totals["revision_loads"] += int(earlier["revision"] != r["revision"])
        last[name] = rows, r
    require(
        (not folder.exists() and not expected)
        or (folder.is_dir() and set(folder.iterdir()) == expected),
        "unexpected function evidence inventory",
    )
    if (root / "owner-events.json").exists():
        from owner_events import verify

        verify(root, d)
    return dict(totals)
