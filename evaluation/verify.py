#!/usr/bin/env python3
"""Independent finite-model certificate verifier and stock Cargo witness replayer.

No Branchline binary, Cargo extension or Rust library is loaded. The expanded
comparison is deliberately bounded. Oversized families are rejected.
"""

import argparse
import hashlib
import itertools
import json
import re
from collections import Counter
from pathlib import Path

from check_records import check_records
from feature_repair import verify as verify_feature_repair
from observations import verify_observations
from project_owners import check as check_projects
from query_graph import check_all
from replay import intervene, replay, signature, verify_repair


def require(ok, explanation):
    if not ok:
        raise ValueError(explanation)


def check_impl_set(w, cause, runs):
    """Proof of a joint edit and the individual restorations that reproduced the error."""
    sites = cause["impl_set"]["sites"]
    label = re.fullmatch(r"remove impl set for ((?:r#)?\w+) \((\d+) additions\)", cause["edit"])
    require(
        label
        and int(label[2]) == len(sites)
        and 2 <= len(sites) <= 8
        and not cause.get("linked")
        and not cause.get("rename")
        and cause["baseline_range"] is None
        and cause["candidate_range"] == sites[0]["range"]
        and cause["first"] == sites[0]["first"]
        and cause["last"] == sites[0]["last"],
        "invalid implementation group",
    )
    expected = runs[w["after"]]
    floor = cause["restored"]
    end = 0
    line = 0
    for site in sites:
        span = site["range"]
        require(
            end <= span["start"] < span["end"]
            and max(1, line) <= site["first"] <= site["last"]
            and site["key"]
            and " for " in site["key"]
            and re.search(r"\b" + re.escape(label[1]) + r"\b", site["key"].rsplit(" for ", 1)[1]),
            "invalid implementation or overlapping range",
        )
        end = span["end"]
        line = site["last"]
        if site["retained"] is None:
            continue
        index = site["retained"]
        require(type(index) is int and floor < index < len(runs), "invalid retained control index")
        record = runs[index]
        require(
            record["role"] == "impl-control"
            and record["status"] == "fail"
            and all(
                record.get(k) == expected.get(k)
                for k in (
                    "revision",
                    "target",
                    "client",
                    "requested",
                    "local",
                    "resolved",
                    "items",
                    "dependency_edge",
                )
            )
            and any(signature(d) == signature(w["diagnostic"]) for d in record["diagnostics"]),
            "individual restoration changed the client or failed to reproduce the error",
        )
        floor = index
    require(floor > cause["restored"], "no separately reproduced implementation")


def check_linked(w, cause, runs):
    """Verify the separate negative control with only the secondary derives removed."""
    group = cause["linked"]
    blocked = group["blocked"]
    control = group["control"]
    require(
        w["after"] < blocked < control < cause["control"]
        and runs[blocked]["role"] == "intervention"
        and runs[blocked]["status"] == "unknown"
        and "Clone" in (runs[blocked].get("detail") or ""),
        "missing blocked derive deletion",
    )
    prior = [c for c in w["causes"] if c["intervention"] == blocked]
    require(
        len(prior) == 1
        and not prior[0]["verified"]
        and not prior[0].get("linked")
        and all(
            prior[0][key] == cause[key]
            for key in ("file", "first", "last", "candidate_range", "scope")
        )
        and prior[0]["edit"].startswith("remove derived Clone for "),
        "wrong primary derive",
    )
    sites = group["sites"]
    names = [item["owner"] for item in sites]
    require(
        0 < len(sites) <= 16
        and len(set(names)) == len(names)
        and all(re.fullmatch(r"(?:r#)?\w+", name) for name in names)
        and prior[0]["edit"].split(" for ", 1)[1] not in names
        and cause["edit"] == prior[0]["edit"] + " together with " + ", ".join(names),
        "wrong dependent derives",
    )
    cuts = [s["range"] for s in sites] + [cause["candidate_range"]]
    ranges = sorted((c["start"], c["end"]) for c in cuts)
    require(
        all(0 <= a < b for a, b in ranges)
        and all(left[1] <= right[0] for left, right in zip(ranges, ranges[1:]))
        and all(0 < s["first"] <= s["last"] for s in sites),
        "overlapping derive edits",
    )
    r = runs[control]
    expected = runs[w["after"]]
    require(
        r["role"] == "linked-control"
        and r["status"] == "fail"
        and all(
            r.get(k) == expected.get(k)
            for k in (
                "revision",
                "client",
                "items",
                "requested",
                "local",
                "resolved",
                "target",
                "dependency_edge",
            )
        )
        and any(signature(d) == signature(w["diagnostic"]) for d in r["diagnostics"]),
        "missing matching negative control",
    )
    return r


def expression(s, selected):
    # Independent two-stack parser. No eval or command interpolation.
    tokens = re.findall(r"[A-Za-z0-9_+.-]+|&&|\|\||[()!]", s)
    require("".join(tokens) == "".join(s.split()), f"bad guard {s}")
    values, ops = [], []
    priority = {"(": 0, "||": 1, "&&": 2, "!": 3}

    def reduce():
        op = ops.pop()
        if op == "!":
            values.append(not values.pop())
        else:
            a, b = values.pop(), values.pop()
            require(op in ("&&", "||"), "unbalanced guard")
            values.append((a and b) if op == "&&" else (a or b))

    for token in tokens:
        if token == ")":
            while ops[-1] != "(":
                reduce()
            ops.pop()
        elif token in ("(", "!"):
            ops.append(token)
        elif token in priority:
            while ops and priority[ops[-1]] >= priority[token]:
                reduce()
            ops.append(token)
        else:
            values.append(token == "true" or token in selected)
    while ops:
        reduce()
    require(len(values) == 1, "malformed guard")
    return values[0]


def effective(closure, request):
    # A fixed point of the declared positive edges. Deliberately independent
    # of the Rust implementation, which constructs one predicate per flag.
    graph = closure["edges"]
    require(set(request) <= set(graph), "undeclared project feature")
    names = set(request)
    if closure["defaults"] and "default" in graph:
        names.add("default")
    while True:
        reached = names.union(*(graph[n] for n in names))
        require(
            reached <= set(graph) and not any(set(n) & set(":/?") for n in reached),
            "non-local implication",
        )
        if reached == names:
            return names
        names = reached


def check_control(con, expected):
    mode = con.get("mode")
    require(
        mode in ("workspace", "hack", "cargo", "rustc") and (expected is None or mode == expected),
        f"control identity mismatch: {mode} versus {expected}",
    )
    if mode == "rustc":
        require(
            con.get("strategy") == "rmeta-v1" and not con["incremental"],
            "unexpected rustc strategy",
        )
    if mode == "workspace":
        require(con.get("jobs") == 2, "unexpected workspace job count")
    if mode == "hack":
        require(
            con.get("cargo hack --version") == "cargo-hack 0.6.39", "unexpected cargo-hack version"
        )


def validate(root, controls, execute, policy_limit=1_000_000, *, edits=False, arms=None):
    report_path = root / "report.json"
    d = json.loads(report_path.read_text())
    require(d["schema"] == "branchline/1", "unknown report")
    family, study, runs = d["family"], d["study"], d["runs"]
    plan = family["plan"]
    from conditional_records import validate as revision_grants

    transfers = revision_grants(d)
    version = d.get("evidence_version", 1)
    require(version in (1, 2), "unknown evidence version")
    if version == 2:
        require(
            len(d["inputs"]["revisions"]) == len(plan["revisions"])
            and len(d["inputs"]["clients"]) == len(plan["consumers"]),
            "incomplete input identities",
        )
        for c, entry in zip(plan["consumers"], d["inputs"]["clients"]):
            require(
                all(bool(c.get(k)) == bool(entry[k]) for k in ("source", "project")),
                "client input type changed",
            )
    if edits:
        require(
            execute and version == 2, "edit replay requires current evidence and ordinary replay"
        )

    def owner(r, ci):
        if version == 2:
            require(r.get("client") == ci, "evidence for a different client")

    features = plan["features"]
    variables = len(features)
    nodes = family["decision_nodes"]
    size = (1 << variables) * len(plan["consumers"]) * len(plan["targets"]) * len(plan["revisions"])
    require(
        size <= policy_limit,
        f"{size} potential worlds exceed exhaustive check limit {policy_limit}",
    )
    seen = set()
    for idx, n in enumerate(nodes, 2):
        key = (n["var"], n["off"], n["on"])
        require(
            0 <= n["var"] < variables and n["off"] != n["on"] and key not in seen, "unreduced graph"
        )
        seen.add(key)
        for kid in key[1:]:
            require(
                isinstance(kid, int)
                and 0 <= kid < idx
                and (kid < 2 or nodes[kid - 2]["var"] > n["var"]),
                "unordered node",
            )

    def holds(i, mask):
        require(isinstance(i, int) and 0 <= i < len(nodes) + 2, "unknown BDD node")
        while i >= 2:
            node = nodes[i - 2]
            i = node["on" if mask & (1 << node["var"]) else "off"]
        return i == 1

    names = {
        m: sorted(f for i, f in enumerate(features) if m & (1 << i)) for m in range(1 << variables)
    }

    def check_region(region, masks):
        true_set = {m for m in names if holds(region["root"], m)}
        require(
            true_set == masks and len(true_set) == region["count"],
            "guard does not match its exact region",
        )
        best = min(true_set, key=lambda m: (m.bit_count(), m)) if true_set else None
        require(
            (names[best] if best is not None else None)
            == (None if region["minimum"] is None else sorted(region["minimum"])),
            "non-minimum feature assignment",
        )
        if "@" not in region["when"]:
            require(
                {m for m, v in names.items() if expression(region["when"], v)} == true_set,
                "incorrect display formula",
            )

    revs = [r["id"] for r in plan["revisions"]]
    clients = [c["id"] for c in plan["consumers"]]
    targets = plan["targets"]
    probes = {p["id"]: p for p in plan["probes"]}
    queries = family["queries"]
    qid = {p: q["id"] for q in queries for p in q["aliases"]}
    require(
        set(qid) == set(probes) and len(qid) == sum(len(q["aliases"]) for q in queries),
        "missing probe aliases",
    )
    for i, q in enumerate(queries):
        require(
            q["id"] == i and all(probes[p]["body"] == q["body"] for p in q["aliases"]),
            "query alias mismatch",
        )
    check_all(root, d)
    check_projects(root, d)
    read_set = set()
    native = d["mode"].get("native_driver", False)
    for i, r in enumerate(runs):
        if native and r["role"] == "batch" and r["status"] == "pass":
            answers = {}
            for record in r["compiler_reads"]:
                q = record["query"]
                require(
                    ("methods" in record) == bool(d["mode"].get("observe_types")),
                    "unexpected method side table",
                )
                answer = (
                    record["typed_nodes"],
                    tuple(record["resolutions"]),
                    record.get("methods"),
                )
                require(
                    q in r["items"]
                    and record["shared"] == (q in answers)
                    and answers.setdefault(q, answer) == answer,
                    "inconsistent native receipt",
                )
                key = (i, q, record["client"], record["guard"])
                require(key not in read_set, "duplicate native read")
                read_set.add(key)
            require(set(answers) == set(r["items"]), "missing native query evidence")
        else:
            require(r.get("compiler_reads") is None, "unexpected native evidence")
        require(
            r["id"] == i and r["revision"] in revs and r["target"] in targets, "bad run reference"
        )
        if r["status"] == "fail":
            require(r["diagnostics"], "coded downstream diagnostic required")
        if r["role"] == "batch" and r["status"] != "unknown":
            if r.get("compiler_parent") is None:
                require(r["wrapper"], "missing compiler receipt")
            else:
                ref = r["compiler_parent"]
                require(0 <= ref < i, "forward or invalid compiler reference")
                parent = runs[ref]
                require(
                    parent["role"] == "batch"
                    and parent["wrapper"]
                    and parent["status"] != "unknown"
                    and all(
                        parent[k] == r[k] for k in ("revision", "target", "requested", "resolved")
                    )
                    and set(r["items"]) < set(parent["items"]),
                    "invalid rustc refinement",
                )
    check_records(root, d, execute)
    input_masks = {}
    active = {}
    for ci, c in enumerate(plan["consumers"]):
        input_masks[ci] = set()
        for mask, flags in names.items():
            if expression(plan.get("support", "true"), flags) and expression(
                c.get("support", "true"), flags
            ):
                input_masks[ci].add(mask)
                active[ci, mask] = {
                    qid[p] for p in c["probes"] if expression(probes[p]["when"], flags)
                }
        check_region(family["clients"][ci]["support"], input_masks[ci])
        needs = {
            m
            for m in input_masks[ci]
            if c.get("source")
            or c.get("project")
            or any(queries[q]["barrier"] is not None for q in active[ci, m])
        }
        check_region(family["clients"][ci]["needs_direct"], needs)
    check_region(family["supported"], set.union(*input_masks.values()))

    expected_keys = set(
        itertools.product(range(len(clients)), range(len(revs)), range(len(targets)))
    )
    world_results = {}
    counters = Counter()
    audit_predictions = {}
    audit_expected = set()
    quarantines = {}
    direct_known = 0
    observed_inputs = {}
    for world in study["worlds"]:
        ci, ri, ti = key = (world["client"], world["revision"], world["target"])
        require(key in expected_keys, "duplicate or extraneous world")
        expected_keys.remove(key)
        require(
            {m for m in names if holds(world["support"], m)} == input_masks[ci], "bad world support"
        )
        c = plan["consumers"][ci]
        outcomes = {}
        for mask in names:
            facts = [fact for fact in world["facts"] if holds(fact["guard"], mask)]
            states = [s for s in ["passed", "failed", "unresolved"] if holds(world[s], mask)]
            if controls and mask in input_masks[ci]:
                supporting = [runs[x["run"]] for x in facts if x["status"] != "unknown"]
                observed_inputs[ri, mask] = (
                    {tuple(sorted(r["resolved"])) for r in supporting},
                    {d["code"] for r in supporting for d in r["diagnostics"]},
                )
            if mask not in input_masks[ci]:
                require(not facts and not states, "outside-support verdict")
                continue
            require(len(states) == 1 and facts, "missing or overlapping verdict")
            present = set()
            for fact in facts:
                if (
                    fact["kind"] in ("direct", "features", "source", "project")
                    and fact["run"] is not None
                ):
                    require(
                        (fact["kind"] == "project")
                        == bool(d["mode"].get("trace_projects") and c.get("project")),
                        "incorrect project instrumentation mode",
                    )
                    owner(runs[fact["run"]], ci)
                if fact["status"] == "unknown":
                    require(fact.get("reason"), "unexplained unknown")
                    continue
                r = runs[fact["run"]]
                require(
                    r["status"] == fact["status"] and r["target"] == targets[ti],
                    "invalid fact reference",
                )
                require(
                    plan["revisions"][revs.index(r["revision"])]["path"]
                    == plan["revisions"][ri]["path"]
                    or (r["id"], ri, fact["query"]) in transfers,
                    "cross-revision evidence",
                )
                demanded = sorted(
                    edge
                    for edge, guard in plan["forward"].items()
                    if expression(guard, names[mask])
                )
                require(
                    r["requested"] == demanded and set(demanded) <= set(r["resolved"]),
                    "forwarding mismatch",
                )
                if fact["kind"] == "source":
                    profile = family["clients"][ci]["source_partition"]
                    require(
                        d["mode"].get("share_features")
                        and c.get("source")
                        and r["role"] == "direct"
                        and not r["items"]
                        and profile["barrier"] is None,
                        "invalid source projection",
                    )
                    for guard, node_id in profile["guards"].items():
                        require(
                            holds(node_id, mask)
                            == expression(guard, names[mask])
                            == expression(guard, r["local"]),
                            "projected source reads different cfg decisions",
                        )
                elif fact["kind"] in ("features", "project"):
                    if fact["kind"] == "project":
                        require(r["project_unit"] and r["wrapper"], "missing project invocation")
                    require(
                        (
                            d["mode"].get("share_features")
                            or (fact["kind"] == "project" and sorted(r["local"]) == names[mask])
                        )
                        and c.get("project")
                        and r["role"] == "direct"
                        and r.get("dependency_edge")
                        and not r["items"],
                        "invalid project projection",
                    )
                    cert = r["feature_closure"]
                    require(
                        cert["defaults"] == c["project"]["default_features"],
                        "project defaults differ",
                    )
                    closure = effective(cert, r["local"])
                    require(
                        closure == effective(cert, names[mask])
                        and closure <= set(cert["resolved"]),
                        "the projected request does not enable the same features",
                    )
                elif fact["kind"] == "direct":
                    require(
                        r["role"] == "direct"
                        and sorted(r["local"]) == names[mask]
                        and set(r["items"]) == active[ci, mask],
                        "different concrete assignment",
                    )
                    if c.get("project"):
                        require(r.get("dependency_edge"), "selected dependency was not verified")
                    present.update(r["items"])
                else:
                    require(
                        r["role"] == "batch"
                        and not holds(family["clients"][ci]["needs_direct"]["root"], mask),
                        "unexpected projection past a barrier",
                    )
                    if fact["kind"] == "item":
                        q = fact["query"]
                        require(
                            q in r["items"]
                            and q in active[ci, mask]
                            and queries[q]["barrier"] is None,
                            "invalid demand",
                        )
                        present.add(q)
                        if native and r["status"] == "pass":
                            require(
                                (r["id"], q, ci, fact["guard"]) in read_set,
                                "compiler evidence lacks this exact guard",
                            )
                        if r["status"] == "fail":
                            require(
                                r["items"] == [q]
                                and any(x["query"] == q for x in r["diagnostics"]),
                                "unisolated failure",
                            )
                    else:
                        require(
                            fact["kind"] == "empty"
                            and not active[ci, mask]
                            and r["status"] == "pass",
                            "invalid empty set",
                        )
            original = [
                f
                for f in facts
                if f.get("reason") not in ("audit incomplete", "audit disagreed", "audit skipped")
            ]
            require(original, "quarantine without original evidence")
            statuses = {f["status"] for f in original}
            require(
                "unknown" in statuses or active[ci, mask] == present,
                "not every active body has evidence",
            )
            predicted = (
                "fail" if "fail" in statuses else "unknown" if "unknown" in statuses else "pass"
            )
            direct = any(
                f["kind"] == "direct"
                or (
                    f["kind"] in ("features", "source")
                    and sorted(runs[f["run"]]["local"]) == names[mask]
                )
                for f in original
            )
            require(direct == holds(world["direct"], mask), "direct summary does not match facts")
            if direct:
                direct_known += int(predicted != "unknown")
            elif d["mode"]["audit"]:
                audit_expected.add((key, mask))
            audit_predictions[key, mask] = predicted
            expected = {"fail": "failed", "pass": "passed", "unknown": "unresolved"}[predicted]
            quarantined = holds(world.get("quarantined", 0), mask)
            require(quarantined == (len(facts) > len(original)), "audit invalidation fact mismatch")
            if quarantined:
                require(not direct, "direct observation was invalidated")
                quarantines[key, mask] = [f.get("reason") for f in facts if f not in original]
                expected = "unresolved"
            require(states == [expected], f"fact disagreement in {key}, mask {mask}")
            outcomes[mask] = expected
            counters[expected] += 1
        world_results[key] = outcomes
    require(not expected_keys, "missing worlds")
    audit_keys = set()
    disputed = set()
    mismatches = 0
    for a in study["audit"]:
        key = (a["client"], a["revision"], a["target"])
        require((key, a["mask"]) not in audit_keys, "duplicate audit")
        audit_keys.add((key, a["mask"]))
        r = runs[a["run"]]
        ci, ri, ti = key
        m = a["mask"]
        owner(r, ci)
        require(
            (key, m) in audit_expected
            and a["predicted"] == audit_predictions[key, m]
            and r["role"] == "audit"
            and a["observed"] == r["status"]
            and r["revision"] == revs[ri]
            and r["target"] == targets[ti]
            and sorted(r["local"]) == names[m]
            and set(r["items"]) == active[ci, m],
            "inconsistent independent audit",
        )
        if a["predicted"] != "unknown" and a["observed"] != a["predicted"]:
            mismatches += int(a["observed"] != "unknown")
            for rev in plan["revisions"] if study.get("revisions") else [plan["revisions"][ri]]:
                disputed.add((rev["path"], ti, tuple(r["requested"])))
    require(
        study["skipped_audits"] == len(audit_expected - audit_keys), "incorrect skipped audit count"
    )
    require(study["disagreements"] == mismatches, "incorrect audit mismatch count")
    for key, m in audit_expected:
        _, ri, ti = key
        requested = tuple(sorted(k for k, g in plan["forward"].items() if expression(g, names[m])))
        if (plan["revisions"][ri]["path"], ti, requested) in disputed:
            require((key, m) in quarantines, "audit disagreement credited a shared batch")
    skipped = audit_expected - audit_keys
    if version == 2:
        require(skipped <= set(quarantines), "skipped audit credited a projection")
    require(all(k in skipped or disputed for k in quarantines), "unsupported quarantine")
    pairs = {(ci, ri, ti) for ci, ri, ti in world_results if ri}
    tally = Counter()
    witnesses = 0
    for row in d["comparisons"]:
        ci, ri, ti = key = (
            clients.index(row["client"]),
            revs.index(row["candidate"]),
            targets.index(row["target"]),
        )
        require(key in pairs, "wrong comparison identity")
        pairs.remove(key)
        before = world_results[ci, 0, ti]
        after = world_results[key]
        check_region(row["support"], set(before))
        verified = set()
        for w in row["witnesses"]:
            require(re.fullmatch(r"witnesses/[0-9]+", w["path"]) is not None, "unsafe witness path")
            a, b = runs[w["before"]], runs[w["after"]]
            owner(a, ci)
            owner(b, ci)
            if plan["consumers"][ci].get("project"):
                require(
                    a.get("dependency_edge") and b.get("dependency_edge"), "missing replay edge"
                )
            require(
                a["role"] == b["role"] == "replay"
                and a["status"] == "pass"
                and b["status"] == "fail"
                and a["revision"] == revs[0]
                and b["revision"] == revs[ri]
                and a["target"] == b["target"] == targets[ti]
                and a["local"] == b["local"] == w["features"]
                and a["items"] == b["items"],
                "incomplete pair",
            )
            require(w["diagnostic"] in b["diagnostics"], "diagnostic drift")
            covered = {m for m in names if holds(w["condition"]["root"], m)}
            check_region(w["condition"], covered)
            require(
                w["mask"] in covered
                and sorted(w["features"]) == names[w["mask"]] == sorted(w["condition"]["minimum"]),
                "wrong witness feature assignment",
            )
            for m in covered:
                require(
                    before[m] == "passed" and after[m] == "failed", "witness outside regression"
                )
                matching = [
                    f
                    for world in study["worlds"]
                    if (world["client"], world["revision"], world["target"]) == key
                    for f in world["facts"]
                    if f["status"] == "fail" and holds(f["guard"], m) and f["query"] == w["query"]
                ]
                require(
                    any(
                        runs[f["run"]]["requested"] == b["requested"]
                        and any(
                            signature(x) == signature(w["diagnostic"])
                            for x in runs[f["run"]]["diagnostics"]
                        )
                        for f in matching
                    ),
                    "witness did not reproduce the originating diagnostic",
                )
            verified.update(covered)
            witnesses += 1
            for cause in w.get("causes", []):
                if cause["verified"]:
                    steps = ["control", "intervention", "restored"]
                    ids = [cause[k] for k in steps]
                    require(
                        w["after"] < ids[0] < ids[1] < ids[2] < len(runs),
                        "invalid intervention sequence",
                    )
                    experiment = [runs[index] for index in ids]
                    require(
                        [r["role"] for r in experiment] == steps, "incorrect intervention roles"
                    )
                    grouped = " together with " in cause["edit"] and cause["edit"].startswith(
                        "remove derived "
                    )
                    require(
                        grouped == bool(cause.get("linked")), "missing or unexpected derive group"
                    )
                    if grouped:
                        owner(check_linked(w, cause, runs), ci)
                    require(
                        cause["edit"].startswith("remove impl set for ")
                        == bool(cause.get("impl_set")),
                        "implementation edit disagrees with its record",
                    )
                    if cause.get("impl_set"):
                        check_impl_set(w, cause, runs)
                    for r in experiment:
                        owner(r, ci)
                        require(
                            all(
                                r[k] == b[k]
                                for k in (
                                    "revision",
                                    "target",
                                    "items",
                                    "local",
                                    "requested",
                                    "resolved",
                                )
                            ),
                            "intervention changed the input configuration",
                        )
                    if version == 2:
                        scope = "project" if plan["consumers"][ci].get("project") else "witness"
                        require(
                            cause["scope"] == scope
                            and all(
                                r.get("dependency_edge") == b.get("dependency_edge")
                                for r in experiment
                            ),
                            "intervention changed the selected client",
                        )
                        require(
                            1 <= cause["first"] <= cause["last"]
                            and 0
                            <= cause["candidate_range"]["start"]
                            < cause["candidate_range"]["end"],
                            "invalid intervention scope",
                        )
                        require(
                            (cause["baseline_range"] is None)
                            == cause["edit"].startswith(
                                (
                                    "remove impl ",
                                    "remove default method ",
                                    "rename default method ",
                                    "remove derived Clone for ",
                                    "remove derived Clone and Copy for ",
                                )
                            ),
                            "intervention description differs from source operation",
                        )
                        renaming = cause["edit"].startswith("rename default method ")
                        require(
                            renaming == bool(cause.get("rename")),
                            "missing or spuriously added rename",
                        )
                        if renaming or cause["edit"].startswith("remove default method "):
                            name = cause["edit"].split(" default method ", 1)[1]
                            trait, _, method = name.partition("::")
                            diag = w["diagnostic"]
                            require(
                                diag["code"] == "E0034"
                                and trait in diag.get("trait_candidates", [])
                                and method
                                and f"`{method}`" in diag["label"],
                                "edit did not match a candidate trait method",
                            )
                            if renaming:
                                rename = cause["rename"]
                                removed = rename["removed_run"]
                                source = [c for c in w["causes"] if c["intervention"] == removed]
                                require(
                                    len(source) == 1
                                    and not source[0]["verified"]
                                    and source[0]["file"] == cause["file"]
                                    and source[0]["edit"] == "remove default method " + name
                                    and source[0]["scope"] == scope
                                    and source[0]["candidate_range"]["start"]
                                    <= cause["candidate_range"]["start"]
                                    < cause["candidate_range"]["end"]
                                    <= source[0]["candidate_range"]["end"]
                                    and w["after"] < removed < cause["control"]
                                    and runs[removed]["role"] == "intervention"
                                    and runs[removed]["status"] == "unknown"
                                    and all(
                                        runs[removed][k] == b[k]
                                        for k in (
                                            "revision",
                                            "target",
                                            "items",
                                            "local",
                                            "requested",
                                            "client",
                                        )
                                    )
                                    and rename["method"] == method
                                    and rename["replacement"] == "__branchline_renamed_" + method
                                    and 1 <= len(rename["calls"]) <= 16,
                                    "unjustified rename",
                                )
                    require(
                        [r["status"] for r in experiment] == ["fail", "pass", "fail"]
                        and all(
                            any(
                                signature(x) == signature(w["diagnostic"]) for x in r["diagnostics"]
                            )
                            for r in experiment[::2]
                        ),
                        "incorrect intervention",
                    )
            if w.get("slice"):
                sl = w["slice"]
                if w["diagnostic"]["code"] == "E0034":
                    candidates = w["diagnostic"].get("trait_candidates", [])
                    require(
                        len(candidates) == 2
                        and len(set(candidates)) == 2
                        and all(t in sl["call"] for t in candidates),
                        "ambiguity slice lost the candidate traits",
                    )
                x, y = runs[sl["before"]], runs[sl["after"]]
                require(sl["path"] == w["path"] + "/minimal", "unexpected slice path")
                for side, origin in [(x, a), (y, b)]:
                    owner(side, ci)
                    require(
                        all(
                            side[k] == origin[k]
                            for k in ("target", "revision", "local", "resolved")
                        ),
                        "slice dropped an input feature or changed revisions",
                    )
                require(
                    x["role"] == y["role"] == "slice"
                    and x["status"] == "pass"
                    and y["status"] == "fail"
                    and any(signature(t) == signature(w["diagnostic"]) for t in y["diagnostics"]),
                    "slice changed the diagnostic",
                )
                if execute:
                    replay(
                        root,
                        dict(sl, diagnostic=w["diagnostic"]),
                        row["target"],
                        d,
                        ci,
                        reduced=True,
                    )
            if execute:
                replay(root, w, row["target"], d, ci)
            if "feature_repair" in w:
                verify_feature_repair(root, w, d, ci, execute=edits)
            if patch := w.get("repair"):
                diag = w["diagnostic"]
                match = re.fullmatch(
                    r"([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)\(\)", patch["original"]
                )
                trait = patch["qualified_trait"]
                require(
                    version == 2
                    and d["mode"].get("repair")
                    and not w.get("repair_note")
                    and plan["consumers"][ci].get("project")
                    and w.get("slice")
                    and diag["code"] == "E0034"
                    and trait in diag["trait_candidates"]
                    and patch["line"] == diag["line"]
                    and Path(patch["file"]).name == diag["file"]
                    and patch["patch"] == w["path"] + "/repair.patch"
                    and match
                    and re.fullmatch("[a-zA-Z_][a-zA-Z0-9_]*", trait)
                    and f"trait {trait} " in w["slice"]["call"]
                    and f"`{match[2]}`" in diag["label"]
                    and patch["replacement"] == f"{trait}::{match[2]}(&{match[1]})",
                    "incorrect trait call repair",
                )
                ids = patch["checks"]
                require(
                    len(ids) == 5
                    and w["after"] < min(ids)
                    and sorted(set(ids)) == ids
                    and max(ids) < len(runs),
                    "incorrect repair order",
                )
                sequence = [
                    (a, "repair-control", "pass"),
                    (b, "repair-control", "fail"),
                    (a, "repair-check", "pass"),
                    (b, "repair-check", "pass"),
                    (b, "repair-restored", "fail"),
                ]
                for rid, (origin, role, status) in zip(ids, sequence, strict=True):
                    step = runs[rid]
                    owner(step, ci)
                    require(
                        step["status"] == status
                        and step["role"] == role
                        and all(
                            step[k] == origin[k]
                            for k in (
                                "revision",
                                "target",
                                "requested",
                                "resolved",
                                "local",
                                "items",
                                "dependency_edge",
                            )
                        )
                        and (status == "pass" or diag in step["diagnostics"]),
                        "repair checks changed inputs or verdicts",
                    )
                if edits:
                    verify_repair(root, w, d)
            if edits:
                for cause in w.get("causes", []):
                    if cause["verified"]:
                        intervene(root, w, cause, d)
        states = {
            s: set()
            for s in [
                "retained",
                "regressed",
                "repaired",
                "still_failing",
                "unresolved",
                "unconfirmed",
            ]
        }
        for m in before:
            verdict = {
                ("passed", "passed"): "retained",
                ("passed", "failed"): "regressed",
                ("failed", "passed"): "repaired",
                ("failed", "failed"): "still_failing",
            }.get((before[m], after[m]), "unresolved")
            if verdict == "regressed" and m not in verified:
                verdict = "unresolved"
                states["unconfirmed"].add(m)
            states[verdict].add(m)
            tally[verdict] += 1
        if "within_support" in row and "@" not in row["within_support"]:
            require(
                {m for m in before if expression(row["within_support"], names[m])} == verified,
                "abbreviated guard changes a supported outcome",
            )
        for key, region in states.items():
            check_region(row[key], region)
        verify_observations(
            root, d, row, (ci, ri, ti), states["retained"], names, holds, check_region, execute
        )
    require(not pairs, "missing comparison")
    counts = d["counts"]
    expected_exit = (
        4
        if mismatches
        else 1
        if tally["regressed"]
        else 3
        if (tally["unresolved"] or study["skipped_audits"] or not counts["classified"])
        else 0
    )
    require(d["exit"] == expected_exit, "incorrect exit status")
    require(
        counts["direct"] == direct_known
        and counts["projected"] + direct_known == counts["classified"]
        and counts["audit_checks"] == len(audit_keys),
        "incorrect evidence totals",
    )
    require(
        counts["regressions"] == tally["regressed"]
        and counts["unresolved_comparisons"] == tally["unresolved"]
        and counts["builds"] == sum(counters.values())
        and counts["unknown_builds"] == counters["unresolved"]
        and counts["classified"] == counters["passed"] + counters["failed"]
        and counts["cargo_checks"] == sum(r.get("compiler_parent") is None for r in runs)
        and counts.get("rustc_refinements", 0)
        == sum(r.get("compiler_parent") is not None for r in runs),
        "incorrect aggregate",
    )
    out = dict(
        builds=dict(counters),
        comparisons=dict(tally),
        witnesses=witnesses,
        audits=len(study["audit"]),
        checks=len(runs),
        controls=[],
    )
    if controls:
        require(
            not study["skipped_audits"] and not disputed, "incomplete audit in timed comparison"
        )
        require(
            len(clients) == len(targets) == 1
            and not counters["unresolved"]
            and not tally["unresolved"],
            "incomplete or multi-client result",
        )
        timing = json.loads((root / "timing.json").read_text())
        require(
            timing["report_sha256"] == hashlib.sha256(report_path.read_bytes()).hexdigest(),
            "report digest mismatch",
        )
        require(
            not d["mode"]["incremental"], "custom compiler cache not permitted in the benchmark"
        )
        if version == 2:
            require(
                timing["incremental"] == d["mode"]["cargo_incremental"],
                "timing and Cargo modes differ",
            )
        if arms is not None:
            require(len(arms) == len(controls), "missing control")
        for index, path in enumerate(controls):
            con = json.loads(path.read_text())
            implied = re.search(r"-(workspace|hack|cargo|rustc)-[0-9]+[.]json$", path.name)
            expected = arms[index] if arms is not None else implied[1] if implied else None
            check_control(con, expected)
            require(
                timing["plan_sha256"] == con["plan_sha256"]
                and timing["host"] == con["host"]
                and d["toolchain"]["rustc"] == con["rustc -Vv"]
                and d["toolchain"]["cargo"].splitlines()[0] == con["cargo -V"]
                and features == con["features"]
                and set(revs) == set(con["revisions"]),
                "control inputs differ",
            )
            for ri, name in enumerate(revs):
                oracle = con["revisions"][name]
                require(
                    len(oracle) == len(input_masks[0]) == len({r["mask"] for r in oracle}),
                    "not exhaustive",
                )
                for r in oracle:
                    outcome = world_results[0, ri, 0][r["mask"]]
                    require(
                        r["success"] == (outcome == "passed"),
                        f"{name} mask {r['mask']}: compiler disagreement",
                    )
                    resolutions, codes = observed_inputs[ri, r["mask"]]
                    require(
                        resolutions == {tuple(sorted(r["resolved"]))},
                        f"{name} mask {r['mask']}: upstream feature closure mismatch",
                    )
                    require(
                        (r["success"] and not r["codes"] and not codes)
                        or (not r["success"] and not codes.isdisjoint(r["codes"])),
                        f"{name} mask {r['mask']}: mismatched compiler errors",
                    )
            out["controls"].append(
                dict(
                    file=path.name,
                    builds=sum(counters.values()),
                    disagreements=0,
                    cpu_seconds=con["cpu_seconds"],
                    relative_rate=con["cpu_seconds"] / timing["cpu_seconds"],
                    same_incremental=timing["incremental"] == con["incremental"],
                )
            )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("result_dir", type=Path)
    parser.add_argument("controls", type=Path, nargs="*")
    parser.add_argument(
        "--replay", action="store_true", help="execute only with trusted local artifacts"
    )
    parser.add_argument(
        "--replay-edits",
        action="store_true",
        help="also reconstruct verified edits in temporary copies",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            validate(
                args.result_dir,
                args.controls,
                args.replay or args.replay_edits,
                edits=args.replay_edits,
            ),
            indent=2,
        )
    )
