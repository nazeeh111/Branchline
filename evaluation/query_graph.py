#!/usr/bin/env python3
"""Independently re-derive every guarded node by a walk from each rustc owner."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from replay import require


def read(path):
    return json.loads(path.read_text())


def check_node_map(graph, run):
    require(
        graph["run"] == run["id"]
        and graph["schema"] in ("branchline-dependencies/1", "branchline-dependencies/2"),
        "wrong graph",
    )
    roots, nodes, groups = graph["roots"], graph["nodes"], graph["groups"]
    reads = run["compiler_reads"]
    requested = {r["query"] for r in reads}
    require(
        [r["query"] for r in roots] == sorted(requested) == sorted(run["items"]), "wrong root set"
    )
    totals = dict(
        owners=len(roots),
        nodes=len(nodes),
        edges=0,
        groups=len(groups),
        shared_by_items=0,
        shared_by_clients=0,
        typeck_computed=0,
        typeck_loaded=0,
        borrowck_computed=0,
        green_recomputed=0,
    )
    incoming = [set() for _ in nodes]
    for ix, n in enumerate(nodes):
        deps = n["dependencies"]
        require(
            all(type(j) is int and 0 <= j < ix for j in deps)
            and deps == sorted(set(deps))
            and re.fullmatch("[a-zA-Z0-9_]+", n["kind"])
            and re.fullmatch("[0-9a-f]{1,16}-[0-9a-f]{1,16}", n["key"])
            and type(n["loaded"]) is bool
            and n["color"] in ("green", "red", "unmarked"),
            "invalid node or edge",
        )
        totals["edges"] += len(deps)
    keys = set()
    for root in roots:
        for field in ("typeck_result", "borrowck_result"):
            if graph["schema"] == "branchline-dependencies/2":
                require(
                    re.fullmatch("[0-9a-f]{1,16}-[0-9a-f]{1,16}", root[field]),
                    "invalid result fingerprint",
                )
            else:
                require(field not in root, "unexpected fingerprint on an old trace")
        stack = [root["typeck"], root["borrowck"]]
        require(all(type(j) is int and 0 <= j < len(nodes) for j in stack), "bad root index")
        t, b = [nodes[j] for j in stack]
        require(
            t["kind"] == "typeck"
            and b["kind"] == "mir_borrowck"
            and t["key"] == b["key"]
            and t["key"] not in keys
            and root["typeck_calls"] == int(not t["loaded"])
            and (not t["loaded"] or t["color"] == "green")
            and not b["loaded"]
            and root["borrowck_calls"] == 1,
            "provider classification mismatch",
        )
        keys.add(t["key"])
        totals["typeck_loaded"] += int(t["loaded"])
        totals["typeck_computed"] += root["typeck_calls"]
        totals["green_recomputed"] += int(t["color"] == "green" and not t["loaded"])
        totals["borrowck_computed"] += root["borrowck_calls"]
        # The Rust implementation propagates interned unions in reverse dependency order.
        # This verifier follows each pair of roots to exhaustion independently.
        demands = {i for i, read in enumerate(reads) if read["query"] == root["query"]}
        visited = set()
        while stack:
            ix = stack.pop()
            if ix in visited:
                continue
            visited.add(ix)
            incoming[ix].update(demands)
            stack.extend(nodes[ix]["dependencies"])
    canonical = {}
    for n, indices in zip(nodes, incoming, strict=True):
        key = tuple(sorted(indices))
        ident = canonical.setdefault(key, len(canonical))
        require(
            indices and n["group"] == ident and ident < len(groups) and groups[ident] == list(key),
            "incorrect guarded demand on query node",
        )
        totals["shared_by_items"] += int(len({reads[i]["query"] for i in indices}) > 1)
        totals["shared_by_clients"] += int(len({reads[i]["client"] for i in indices}) > 1)
    require(
        len(canonical) == len(groups) and run["query_graph"] == totals, "incorrect graph totals"
    )
    return totals


def check_lanes(report):
    """Rebuild the private cache partition, including unsuccessful batches."""
    mode = report["mode"]
    family = mode.get("family_cache", False)
    incremental = mode["incremental"]
    require(
        type(family) is bool
        and type(incremental) is bool
        and (not family or incremental)
        and not (incremental and mode["direct"]),
        "invalid compiler cache mode",
    )
    lanes = {}
    for run in report["runs"]:
        if not incremental or run["role"] != "batch":
            require(run.get("lane") is None, "unexpected private compiler directory")
            continue
        key = (run["target"],)
        if not family:
            key += (tuple(run["requested"]), tuple(run["items"]))
        require(
            run.get("compiler_parent") is None
            and type(run.get("lane")) is int
            and run["lane"] == lanes.setdefault(key, len(lanes)),
            "wrong compiler cache partition",
        )
    return len(lanes)


def classify(out, report):
    """Pair equal typeck keys only across consecutive successful batches in a lane."""
    require(report["mode"].get("trace_queries"), "no query trace to pair")
    prior = {}
    lanes = check_lanes(report)
    effects = Counter()
    evidence = []
    family = report["mode"].get("family_cache", False)
    for run in report["runs"]:
        if run["role"] != "batch":
            continue
        lane = run["lane"]
        previous = prior.pop(lane, None)
        # A failed or unavailable session breaks the chain. Do not credit any
        # later load to a particular input across that boundary.
        if run["status"] != "pass":
            continue
        graph = read(out / "query-graphs" / (str(run["id"]) + ".json"))
        roots = {}
        for owner in graph["roots"]:
            item = owner["query"]
            node = graph["nodes"][owner["typeck"]]
            roots[item] = (node["key"], owner["typeck"], owner.get("typeck_result"))
            if previous is None:
                effects["unpaired_load" if node["loaded"] else "unpaired_compute"] += 1
                continue
            old, identities = previous
            if item not in identities or identities[item][0] != node["key"]:
                require(
                    not node["loaded"],
                    "cache loaded an owner absent from the previous successful batch",
                )
                effects["new_item"] += 1
                continue
            if node["loaded"]:
                require(
                    owner.get("typeck_result") == identities[item][2],
                    "loaded result fingerprint changed",
                )
            feature = run["requested"] != old["requested"]
            revision = run["revision"] != old["revision"]
            kind = (
                "both"
                if feature and revision
                else "features"
                if feature
                else "revisions"
                if revision
                else "same"
            )
            loaded = node["loaded"]
            effects[kind + ("_load" if loaded else "_compute")] += 1
            if feature:
                require(family, "changed request in a fixed lane")
                if loaded:
                    evidence.append(
                        dict(
                            previous=old["id"],
                            current=run["id"],
                            item=item,
                            key=node["key"],
                            before=old["requested"],
                            after=run["requested"],
                            resolved_before=old["resolved"],
                            resolved_after=run["resolved"],
                            previous_typeck=identities[item][1],
                            revisions=[old["revision"], run["revision"]],
                            typeck=owner["typeck"],
                            guards=[
                                a["guard"] for a in run["compiler_reads"] if a["query"] == item
                            ],
                        )
                    )
        prior[lane] = (run, roots)
    return lanes, dict(effects), evidence


def check_all(root, report):
    check_lanes(report)
    enabled = report["mode"].get("trace_queries", False)
    if enabled:
        require(
            report["mode"]["incremental"] and report["mode"]["native_driver"], "invalid graph mode"
        )
    expected = set()
    totals = Counter()
    for i, run in enumerate(report["runs"]):
        want = enabled and run["role"] == "batch" and run["status"] == "pass"
        require(want == ("query_graph" in run), "missing or unearned query graph")
        if want:
            path = root / "query-graphs" / f"{i}.json"
            require(
                run["id"] == i and run["lane"] is not None and not path.is_symlink(),
                "invalid graph identity",
            )
            expected.add(path.name)
            totals.update(check_node_map(read(path), run))
    if enabled:
        folder = root / "query-graphs"
        actual = {p.name for p in folder.iterdir()} if folder.exists() else set()
        require(actual == expected, "orphan query graph")
    return dict(totals)


def provider_events(root):
    from profile import summarize

    return {
        str(r["run"]): [
            q
            for q in r["queries"]
            if q["query"] in ("typeck", "mir_borrowck")
            and q["event"] in ("Query", "IncrementalLoadResult")
        ]
        for r in summarize(root)
    }


def crosscheck(root, report, events):
    require(
        set(events) == {str(r["id"]) for r in report["runs"] if r["wrapper"]},
        "profile inventory changed",
    )
    matched = 0
    for run in report["runs"]:
        if "query_graph" not in run:
            continue
        i = run["id"]
        graph = read(root / "query-graphs" / f"{i}.json")
        expected = Counter()
        for owner in graph["roots"]:
            q = owner["query"]
            t = graph["nodes"][owner["typeck"]]
            expected[q, "typeck", "IncrementalLoadResult" if t["loaded"] else "Query"] += 1
            expected[q, "mir_borrowck", "Query"] += 1
            matched += 1
        actual = Counter()
        for row in events[str(i)]:
            actual[row["item"], row["query"], row["event"]] += row["count"]
        require(
            expected == actual,
            f"run {i} disagrees with rustc self-profile: {expected - actual}, {actual - expected}",
        )
    return matched


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "--profiles", action="store_true", help="read the original raw rustc profiles"
    )
    parser.add_argument(
        "--save", action="store_true", help="write the selected profile events to a new file"
    )
    args = parser.parse_args()
    report = read(args.root / "report.json")
    counts = check_all(args.root, report)
    require(counts.get("owners", 0) > 0 and report["mode"]["profile_queries"], "no profiled owners")
    path = args.root / "providers.json"
    if args.profiles:
        events = provider_events(args.root)
    else:
        require(not args.save, "save needs --profiles")
        events = read(path)
    require(crosscheck(args.root, report, events) == counts["owners"], "wrong owner count")
    if args.save:
        with path.open("x") as out:
            print(json.dumps(events, indent=2, sort_keys=True), file=out)
    print("GUARDED_GRAPH", json.dumps(counts, sort_keys=True))
