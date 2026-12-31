#!/usr/bin/env python3
"""Independently verify file-selection coverage, minimality, controls and replays."""

import argparse
import copy
import itertools
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def paths(values, n):
    require(
        isinstance(values, list)
        and values == sorted(set(values))
        and all(type(i) is int and 0 <= i < n for i in values),
        "invalid file selection",
    )
    return frozenset(values)


def outcome(run):
    if run["status"] == "fail" and not any(d["query"] == 0 for d in run["diagnostics"]):
        return "unknown"
    return run["status"]


def verify_profile(data, p, run, n, used):
    """Check that the trial log, control map, and input contract agree."""
    (host,) = [
        line.split(": ", 1)[1] for line in data["rustc"].splitlines() if line.startswith("host: ")
    ]
    require(
        p["actual_target"] == (host if p["target"] == "host" else p["target"]), "effective target"
    )
    require(p["caller"] == "pub fn __bl_q0() {\n" + data["probe"] + "\n}\n", "changed caller")
    manifest = tomllib.loads(p["manifest"])
    require(
        manifest["dependencies"]
        == {
            "api": {
                "path": "../api",
                "package": data["package"],
                "features": p["features"],
                "default-features": data["defaults"],
            }
        }
        and manifest["lib"] == {"path": "src/lib.rs"}
        and manifest["package"]
        == dict(name="branchline_subject", edition="2021", version="0.0.0", publish=False)
        and set(manifest) == {"workspace", "package", "dependencies", "lib", "features"}
        and not manifest["workspace"]
        and all(v == [] for v in manifest["features"].values()),
        "changed dependency contract",
    )
    if p["lock"] is not None:
        lock = tomllib.loads(p["lock"])
        packages = {v["name"] for v in lock["package"] if "source" not in v}
        require({"branchline_subject", data["package"]} <= packages, "unbound lockfile")
    bindings = {}
    ordinary_ids = set()
    anchor = None
    for trial in p["trials"]:
        i = trial["run"]
        require(
            type(i) is int and i == len(used) and i < len(data["runs"]),
            "duplicated or reordered trial",
        )
        r = data["runs"][i]
        role = r["role"]
        require(
            role == "isolate-control" or (role == "batch" and data["driver"]), "invalid trial role"
        )
        run(i, role, p)
        require(
            trial["result"] == outcome(r) and trial["lock_from"] == anchor,
            "wrong eligibility or lock binding",
        )
        bindings[i] = paths(trial["selected"], n)
        used.add(i)
        if role == "isolate-control":
            ordinary_ids.add(i)
        if outcome(r) != "unknown":
            if anchor is None and p["lock"] is not None:
                require(
                    role == "isolate-control" and r["resolved"] == p["resolved"],
                    "no ordinary resolution",
                )
                anchor = i
            if not p["disagreement"]:
                require(anchor is not None and r["resolved"] == p["resolved"], "feature drift")
    require(
        ordinary_ids == {c["run"] for c in p["controls"]}
        and len(ordinary_ids) == len(p["controls"]),
        "missing, repeated or unused ordinary trial",
    )
    for item in p["controls"] + p["cells"]:
        require(bindings.get(item["run"]) == paths(item["selected"], n), "selection mismatch")
    require(len({c["run"] for c in p["cells"]}) == len(p["cells"]), "repeated representative")
    require((anchor is None) == (p["lock"] is None) == (p["resolved"] is None), "lock origin")
    return bindings


def identity(d):
    return tuple(d[k] for k in ("code", "message", "label", "file", "line", "column")) + (
        tuple(d.get("trait_candidates", [])),
    )


def primary(run):
    return {identity(d) for d in run["diagnostics"] if d["query"] == 0}


def raw_identity(m, span):
    candidates = []
    code = (m.get("code") or {}).get("code")
    if code == "E0034":
        for child in m["children"]:
            text = child["message"]
            if child["level"] != "note" or not text.startswith("candidate #"):
                continue
            marker = " is defined in the trait `"
            if marker not in text or not text.endswith("`"):
                candidates = []
                break
            name = text.split(marker, 1)[1][:-1].split("::")[-1]
            if not name.removeprefix("r#").isidentifier():
                candidates = []
                break
            candidates.append(name)
    return (
        code,
        m["message"],
        span.get("label") or "",
        "lib.rs",
        span["line_start"],
        span["column_start"],
        tuple(sorted(candidates)) if len(candidates) >= 2 else (),
    )


def ordinary(e, f):
    require(
        outcome(e) == outcome(f) and (outcome(e) == "unknown" or e["resolved"] == f["resolved"]),
        "different verdicts",
    )
    if outcome(e) == "fail":
        require(primary(e) & primary(f), "missing ordinary diagnostic")


def subcube(key):
    return int(key.replace("*", "0"), 2), int(key.replace("*", "1"), 2)


def contains(key, choice):
    return all(c == "*" or (c == "1") == (i in choice) for i, c in enumerate(key))


def hints(guard, rollback):
    bit = "0" if rollback else "1"
    return frozenset(i for i, c in enumerate(guard) if c == bit)


def expected(cells, rollback):
    # A region can contain a proper subset iff its required choices form
    # one. Enumerate inclusions independently of the traversal order.
    needed = "pass" if rollback else "fail"
    signs = [(hints(k, rollback), val) for k, val in cells]
    other = "fail" if rollback else "pass"
    return {
        x for x, s in signs if x and s == needed and not any(y < x and t != other for y, t in signs)
    }


def check_edits(files, units=None):
    """Validate ordering, matching unchanged gaps and half-open byte offsets."""
    names = [e["path"] for e in files]
    require(names == sorted(names), "unsorted source paths")
    for path, block in itertools.groupby(files, key=lambda e: e["path"]):
        group = list(block)
        if len(group) == 1 and not group[0].get("hunk"):
            continue
        require(path.endswith(".rs"), "non-Rust fragment")
        prior = [0, 0]
        last = [1, 1]
        lengths = [group[0][k + "_bytes"] for k in ("before", "after")]
        for j, edit in enumerate(group):
            require(edit.get("hunk"), "full-file edit overlaps a fragment")
            gaps = []
            lines = []
            for i, side in enumerate(("before", "after")):
                r = edit["hunk"][side]
                require(
                    lengths[i] == edit[side + "_bytes"]
                    and 0 <= prior[i] <= r["start"] <= r["end"] <= lengths[i]
                    and last[i] <= r["line"]
                    and r["count"] >= 0
                    and ((r["end"] == r["start"]) == (r["count"] == 0)),
                    "invalid source range",
                )
                gaps.append(r["start"] - prior[i])
                lines.append(r["line"] - last[i])
                prior[i] = r["end"]
                last[i] = r["line"] + r["count"]
            require(
                gaps[0] == gaps[1]
                and lines[0] == lines[1]
                and (units == "items" or not j or lines[0] > 6),
                "overlapping or inconsistent line groups",
            )
        require(lengths[0] - prior[0] == lengths[1] - prior[1], "unmatched suffix")


def overlaps(a, b):
    return not (a[0] & ~b[1] or b[0] & ~a[1])


def intersection_size(query, regions):
    return sum(
        1 << ((query[1] & hi) ^ (query[0] | lo)).bit_count()
        for lo, hi in regions
        if overlaps(query, (lo, hi))
    )


def check_switches(profile, n, regions, controls):
    switches = profile.get("switches")
    if switches is None:
        return
    outcomes = {s: [subcube(g) for g, status in regions if status == s] for s in ("pass", "fail")}
    actual = {}
    for edge in switches:
        edit = edge["edit"]
        key = (edit, edge["breaks"])
        require(type(edit) is int and 0 <= edit < n and key not in actual, "duplicate switch")
        bit = 1 << (n - 1 - edit)
        extent = 0
        seen = []
        before = paths(edge["passing"], n)
        after = paths(edge["failing"], n)
        require(
            before ^ after == {edit} and (edit in after) == edge["breaks"],
            "not a one-edit comparison",
        )
        for group, k in [(before, "pass_check"), (after, "fail_check")]:
            require(edge[k] == controls.get(group, {}).get("id"), "wrong transition control")
        require(edge["when"] and any(contains(g, before) for g in edge["when"]), "missing example")
        for guard in edge["when"]:
            require(
                len(guard) == n and guard[edit] == "*" and set(guard) <= set("01*"), "missing pivot"
            )
            lo, hi = subcube(guard)
            require(
                not any(overlaps((lo, hi), other) for other in seen), "overlapping switch context"
            )
            seen.append((lo, hi))
            size = 1 << (guard.count("*") - 1)
            extent += size
            for is_on in [False, True]:
                desired = "fail" if is_on == edge["breaks"] else "pass"
                side = (lo | bit, hi) if is_on else (lo, hi ^ bit)
                require(
                    intersection_size(side, outcomes[desired]) == size, "invalid causal contrast"
                )
        require(str(extent) == edge["contexts"], "switch count")
        actual[key] = extent
    # Independent complete enumeration for the small audit profiles.
    if n <= 14:
        expected = {}
        table = [None] * (1 << n)
        for guard, state in regions:
            lo, hi = subcube(guard)
            free = hi ^ lo
            mask = free
            while True:
                table[lo | mask] = state
                if not mask:
                    break
                mask = (mask - 1) & free
        for j in range(n):
            bit = 1 << (n - 1 - j)
            for m, v in enumerate(table):
                if not m & bit and {v, table[m | bit]} == {"pass", "fail"}:
                    key = (j, v == "pass")
                    expected[key] = expected.get(key, 0) + 1
        require(expected == actual, "omitted transitions")


def joint_regions(data, n):
    """Recompute the joint outcome with integer intervals in the Boolean lattice."""
    summary = data["joint"]
    if summary["stopped"]:
        require(
            [summary[k] for k in ("passed", "failed", "unresolved", "minimal_rollbacks")]
            == ["0", "0", str(1 << n), []],
            "combined limit",
        )
        return
    full = (1 << n) - 1
    regions = [(0, full, "pass")]
    for p in data["profiles"]:
        require(p["disagreement"] is None, "combined quarantined runs")
        cells = [(*subcube(c["guard"]), c["status"]) for c in p["cells"]]
        cells.extend((*subcube(g), "unknown") for g in p["pending"])
        merged = []
        for lo, hi, prev in regions:
            if prev == "fail":
                merged.append((lo, hi, prev))
                continue
            for a, b, status in cells:
                lower, upper = a | lo, b & hi
                if lower & ~upper:
                    continue
                merged.append(
                    (lower, upper, status if prev == "pass" or status == "fail" else "unknown")
                )
        require(len(merged) <= 8192, "combined evidence exceeds domain")
        regions = merged
    for label, k in [("pass", "passed"), ("fail", "failed"), ("unknown", "unresolved")]:
        count = sum(1 << (lo ^ hi).bit_count() for lo, hi, state in regions if state == label)
        require(summary[k] == str(count), "incorrect joint count")
    ok = all(p["baseline"] == "pass" for p in data["profiles"]) and any(
        p["candidate"] == "fail" for p in data["profiles"]
    )
    best = []
    if ok:
        for lo, hi, state in regions:
            if state != "pass" or any(
                hi != v and (hi | v) == v and outcome != "fail" for u, v, outcome in regions
            ):
                continue
            best.append([i for i in range(n) if not hi & (1 << (n - 1 - i))])
    require(
        sorted(best, key=lambda x: (len(x), x)) == summary["minimal_rollbacks"],
        "wrong joint rollback set",
    )


def check_patches(data, run, used):
    ps = data["profiles"]
    width = len(ps)
    roles = ["isolate-original", "isolate-rollback", "isolate-reverse"]
    for i, patch in enumerate(data["patches"]):
        require(
            data["patch_requested"]
            and i < 8
            and patch["edits"] == data["joint"]["minimal_rollbacks"][i],
            "unlicensed patch",
        )
        steps = []
        for j, k in enumerate(patch["trials"]):
            require(k == len(used) and j < 3 * width, "duplicate patch control")
            used.add(k)
            steps.append(run(k, roles[j // width], ps[j % width]))
        if patch["reason"]:
            require(patch["file"] is None and patch["diff"] is None, "unverified patch exposed")
            continue
        require(
            patch["file"] == f"rollback-{i + 1}.patch"
            and patch["diff"].startswith("diff --git ")
            and len(steps) == 3 * width
            and len(patch["locks"]) == width,
            "incomplete rollback check",
        )
        require(any(outcome(r) == "fail" for r in steps[:width]), "no reproduced failure")
        for j, p in enumerate(ps):
            a, b, c = steps[j::width]
            ordinary(a, c)
            require(
                outcome(a) != "unknown" and outcome(b) == "pass" and a["resolved"] == b["resolved"],
                "unverified profile",
            )
            packages = tomllib.loads(patch["locks"][j])["package"]
            require(
                {data["package"], "branchline_subject"} <= {q["name"] for q in packages},
                "unbound patch lock",
            )
            if outcome(a) == "fail":
                require(p["candidate"] == "fail", "candidate discrepancy")
                endpoint = next(
                    r["run"] for r in p["controls"] if len(r["selected"]) == len(data["edits"])
                )
                require(primary(a) & primary(data["runs"][endpoint]), "unrelated candidate failure")


def validate(data, *, complete=False, requests=None):
    require(data["schema"] == "branchline-isolate/1", "schema")
    if data.get("frozen"):
        require(
            data["source_only"] and data["frozen"] == sorted(set(data["frozen"])), "ignored inputs"
        )
    witness = data.get("witness")
    if witness:
        (p,) = data["profiles"]
        require(
            witness["caller"] == data["probe"]
            and witness["defaults"] == data["defaults"]
            and witness["package"] == data["package"]
            and witness["target"] == p["target"]
            and witness["features"] == p["features"],
            "different witness contract",
        )
        expect = witness["diagnostic"]
        for r in data["runs"]:
            if r["status"] != "fail" or r["role"] == "batch":
                continue
            require(
                any(
                    d["query"] == 0
                    and d["line"] == expect["line"] + int(r["role"] == "batch")
                    and all(
                        d[k] == expect[k] for k in ("code", "message", "label", "file", "column")
                    )
                    and d.get("trait_candidates", []) == expect.get("trait_candidates", [])
                    for d in r["diagnostics"]
                ),
                "different witness error",
            )
    require(data["evidence_version"] in (2, 3), "missing trial log")
    observed = [dict(target=p["target"], features=p["features"]) for p in data["profiles"]]
    if requests is not None:
        require(observed == requests, "different expected build requests")
    if data["evidence_version"] == 3:
        require(data["requests"] == observed, "missing or changed requested profile")
        for p in data["profiles"]:
            fixed = witness["caller_features"] if witness else None
            require(p["local"] == (fixed["active"] if fixed else []), "lost local features")
            if fixed:
                declared = fixed["declared"]
                require(
                    all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}", f) for f in declared)
                    and len(declared) == len(set(declared))
                    and list(tomllib.loads(p["manifest"])["features"]) == declared
                    and p["local"] == [f for f in declared if f in p["local"]],
                    "inconsistent caller features",
                )
    mode = data["source_mode"]
    if data.get("caller_barrier") is not None:
        require(mode == "direct" and bool(data["caller_barrier"]), "non-isolated caller was shared")
    if data.get("allow_build_script", False):
        require(mode == "direct", "scripted library cannot share compiler observations")
    require(
        mode in ("file-loader", "dep-info", "direct") and data["driver"] == (mode == "file-loader"),
        "compiler mode",
    )
    files = data["edits"]
    n = len(files)
    full = frozenset(range(n))
    require(0 < n <= 512 and data["selections"] == str(1 << n), "width or decimal count")
    names = [e["path"] for e in files]
    units = data.get("units")
    require(units in (None, "items", "hunks", "files", "split"), "unknown edit units")
    for e in files:
        if "declaration" in e:
            name = e["declaration"]
            require(
                units == "items"
                and e.get("hunk")
                and isinstance(name, str)
                and 0 < len(name) <= 161
                and not any(ord(c) < 32 for c in name),
                "invalid declaration label",
            )
        if units == "files":
            require("hunk" not in e, "unexpected fragment")
    order = data.get("priority", [])
    require(
        isinstance(order, list)
        and all(type(i) is int and 0 <= i < n for i in order)
        and len(order) == len(set(order)),
        "invalid search priority",
    )
    check_edits(files, units)
    for s in names:
        p = PurePosixPath(s)
        require(
            s == str(p)
            and s.startswith("src/")
            and ".." not in p.parts
            and all(ord(c) >= 32 for c in s),
            "invalid source path",
        )
    runs = data["runs"]
    require(
        len(runs) <= data["budget"] and all(r["id"] == i for i, r in enumerate(runs)),
        "invalid run table",
    )
    require(
        data["profiles"]
        and len({(p["target"], tuple(p["features"])) for p in data["profiles"]})
        == len(data["profiles"]),
        "repeated configuration",
    )

    def run(i, kind, p):
        require(type(i) is int and 0 <= i < len(runs), "invalid evidence reference")
        r = runs[i]
        require(
            r["target"] == p["target"]
            and r["requested"] == p["features"]
            and r["role"] == kind
            and r["items"] == [0]
            and r["client"] == 0
            and r["local"] == p.get("local", [])
            and r["revision"] == "overlay",
            "wrong run context",
        )
        require(
            r["wrapper"] == (kind == "batch") or r["status"] == "unknown", "wrong compiler mode"
        )
        return r

    used = set()
    for p in data["profiles"]:
        bindings = verify_profile(data, p, run, n, used)
        controls = {}
        for c in p["controls"]:
            point = paths(c["selected"], n)
            require(point not in controls, "duplicate control")
            controls[point] = run(c["run"], "isolate-control", p)
        require(p["ordinary_complete"] == (len(controls) == 1 << n), "ordinary coverage")
        if complete:
            require(
                p["ordinary_complete"] and not p["disagreement"] and p["unresolved"] == "0",
                "expected exhaustive evidence",
            )
        for pt, field in [(frozenset(), "baseline"), (full, "candidate")]:
            require(
                p[field] == outcome(controls.get(pt, {"status": "unknown"})), "incorrect endpoint"
            )
        regions = []
        for cell in p["cells"]:
            key = cell["guard"]
            point = paths(cell["selected"], n)
            require(contains(key, point), "uncovered representative")
            reads = cell["inputs"]
            r = run(cell["run"], "isolate-control", p)
            require(
                controls.get(point) == r and outcome(r) == cell["status"], "wrong representative"
            )
            observer = cell.get("observer")
            require(
                (observer is not None) == bool(reads and data["driver"]),
                "unbound native observation",
            )
            if reads:
                kinds = {"text", "binary", "present", "missing", "missing_library"}
                require(
                    set(reads) == kinds | {"dependencies"}
                    and "src/lib.rs" in reads["dependencies"]
                    and cell["status"] != "unknown",
                    "invalid Cargo dependencies",
                )
                if mode == "dep-info":
                    require(not any(reads[k] for k in kinds), "unexpected observer events")
                else:
                    require(
                        mode == "file-loader"
                        and "src/lib.rs" in reads["text"]
                        and set(reads["text"] + reads["binary"]) == set(reads["dependencies"]),
                        "different dependency sets",
                    )
                    native = run(observer, "batch", p)
                    require(
                        bindings.get(observer) == point
                        and outcome(native) == outcome(r)
                        and native["resolved"] == r["resolved"],
                        "wrong native selection",
                    )
                    if cell["status"] == "pass":
                        require(
                            native["compiler_reads"]
                            and all(
                                x["query"] == 0 and x["client"] == 0
                                for x in native["compiler_reads"]
                            ),
                            "no successful rustc query",
                        )
                    else:

                        def site(d, offset):
                            return (
                                d["code"],
                                d["file"],
                                d["line"] - offset,
                                d["column"],
                                tuple(d.get("trait_candidates", [])),
                            )

                        require(
                            {site(d, 0) for d in r["diagnostics"] if d["query"] == 0}
                            & {site(d, 1) for d in native["diagnostics"] if d["query"] == 0},
                            "wrong native failure site",
                        )
                for seq in reads.values():
                    require(
                        seq == sorted(set(seq))
                        and all(
                            not PurePosixPath(s).is_absolute()
                            and ".." not in PurePosixPath(s).parts
                            for s in seq
                        ),
                        "invalid read record",
                    )
                active = set(reads["text"] + reads["binary"] + reads.get("dependencies", []))
                require(
                    not (active | set(reads["present"])) & set(reads["missing"]),
                    "contradictory reads",
                )
                fixed = {
                    i
                    for i, e in enumerate(files)
                    if e["path"] in active or e["before_bytes"] is None or e["after_bytes"] is None
                }
            else:
                require(controls.get(point) == r, "unbound individual build")
                fixed = full
            expected_key = "".join(str(int(i in point)) if i in fixed else "*" for i in range(n))
            require(key == expected_key, "unlicensed source projection")
            regions.append((key, outcome(r)))
        regions.extend((k, "unknown") for k in p["pending"])
        scales = []
        totals = dict(pass_count=0, fail=0, unknown=0)
        for key, state in regions:
            require(len(key) == n and set(key) <= set("01*"), "invalid Boolean region")
            lo, hi = subcube(key)
            require(all((a & ~hi) or (lo & ~b) for a, b in scales), "overlapping evidence")
            scales.append((lo, hi))
            totals["pass_count" if state == "pass" else state] += 1 << key.count("*")
        require(sum(totals.values()) == 1 << n, "partition has a hole")
        if p["disagreement"]:
            require(
                (p["passed"], p["failed"], p["unresolved"]) == ("0", "0", str(1 << n))
                and not p["minimal_failures"]
                and not p["minimal_rollbacks"],
                "quarantine leak",
            )
            continue
        require(
            [p[k] for k in ("passed", "failed", "unresolved")] == list(map(str, totals.values())),
            "false headline",
        )
        for point, r in controls.items():
            for c in p["cells"]:
                if contains(c["guard"], point):
                    ordinary(r, runs[c["run"]])
        check_switches(p, n, regions, controls)
        missing = 0
        for rollback, key in enumerate(["minimal_failures", "minimal_rollbacks"]):
            admissible = p["baseline"] == "pass" and (not rollback or p["candidate"] == "fail")
            candidates = expected(regions, rollback) if admissible else set()
            found = set()
            for item in p[key]:
                selected = paths(item["paths"], n)
                require(selected in candidates and selected not in found, "uncertified minimal set")
                found.add(selected)
                require(len(item["reversals"]) == len(selected), "missing omission")
                for group, i in [
                    (selected, item["check"]),
                    *(
                        (selected - {j}, k)
                        for j, k in zip(item["paths"], item["reversals"], strict=True)
                    ),
                ]:
                    s = full - group if rollback else group
                    require(
                        controls[s]["id"] == i
                        and outcome(controls[s])
                        == ("pass" if bool(rollback) == (group == selected) else "fail"),
                        "incorrect control",
                    )
            missing += len(candidates - found)
        require(p["controls_missing"] == missing, "dropped certified combination")
    if "joint" in data:
        joint_regions(data, n)
        check_patches(data, run, used)
    seen_projects = set()
    for case in data["projects"]:
        key = (case["profile"], case["failure"], case.get("switch"))
        require(key not in seen_projects and data["export"], "duplicate or unwanted project")
        seen_projects.add(key)
        for attempt in case["attempts"]:
            require(attempt["run"] == len(used), "duplicate or out of order replay")
            used.add(attempt["run"])
            run(attempt["run"], "isolate-project", data["profiles"][case["profile"]])
        if not case["confirmed"]:
            continue
        pi, fi = case["profile"], case["failure"]
        p = data["profiles"][pi]
        if fi is None:
            switch = p["switches"][case["switch"]]
            require(
                switch["pass_check"] is not None
                and switch["fail_check"] is not None
                and not p["minimal_failures"]
                and case["directory"] == f"cases/p{pi + 1}-1",
                "unbound conditional pair",
            )
            base = switch["pass_check"]
            after = switch["fail_check"]
        else:
            require(
                case.get("switch") is None and case["directory"] == f"cases/p{pi + 1}-{fi + 1}",
                "unexpected project path",
            )
            after = p["minimal_failures"][fi]["check"]
            base = next(c["run"] for c in p["controls"] if not c["selected"])
        require([a["side"] for a in case["attempts"]] == ["before", "break"], "incomplete replay")
        for a, control in zip(case["attempts"], [base, after], strict=True):
            ordinary(run(a["run"], "isolate-project", p), runs[control])
    require(used == set(range(len(runs))), "unaccounted evidence")
    code = (
        4
        if any(p["disagreement"] for p in data["profiles"])
        else 1
        if any(p["baseline"] == "pass" and int(p["failed"]) for p in data["profiles"])
        else 3
        if any(
            int(p["unresolved"])
            or p["baseline"] != "pass"
            or bool(witness)
            and p["candidate"] != "fail"
            or p["controls_missing"]
            or data["audit"]
            and not p["ordinary_complete"]
            for p in data["profiles"]
        )
        else 0
    )
    require(data["exit"] == code, "exit status")
    return data


def replay(root, data):
    for case in data["projects"]:
        require(case["confirmed"], "advertised witness incomplete")
        p = data["profiles"][case["profile"]]
        for attempt in case["attempts"]:
            path = root / case["directory"] / attempt["side"] / "client"
            require(
                (path / "src/lib.rs").read_text() == p["caller"]
                and (path / "Cargo.toml").read_text() == p["manifest"]
                and (path / "Cargo.lock").read_text() == p["lock"],
                "export changed",
            )
            cmd = [
                "cargo",
                "--config",
                "resolver.lockfile-path=" + json.dumps(str(path / "Cargo.lock")),
                "check",
                "--lib",
                "--locked",
                "--offline",
                "--no-default-features",
                "--message-format=json",
                "--target",
                p["actual_target"],
            ]
            if p.get("local"):
                cmd.extend(["--features", ",".join(p["local"])])
            with tempfile.TemporaryDirectory(prefix="replay selection ") as tmp:
                env = dict(
                    os.environ,
                    CARGO_TARGET_DIR=tmp,
                    CARGO_BUILD_BUILD_DIR=tmp,
                    RUSTC_WRAPPER="",
                    RUSTC_WORKSPACE_WRAPPER="",
                    CARGO_ENCODED_RUSTFLAGS="",
                )
                for key in (
                    "CARGO_RESOLVER_LOCKFILE_PATH",
                    "RUSTFLAGS",
                    "BRANCHLINE_INPUT_LOG",
                    "BRANCHLINE_INPUT_ROOT",
                    "CARGO_BUILD_TARGET",
                ):
                    env.pop(key, None)
                proc = subprocess.run(
                    cmd, cwd=path, env=env, text=True, capture_output=True, timeout=600
                )
            run = data["runs"][attempt["run"]]
            if run["status"] == "pass":
                require(proc.returncode == 0, proc.stderr[-640:])
            else:
                errors = [json.loads(s) for s in proc.stdout.splitlines()]
                messages = {
                    raw_identity(e["message"], span)
                    for e in errors
                    if e["reason"] == "compiler-message"
                    and e["message"]["level"] == "error"
                    and Path(e["manifest_path"]).parent == path
                    for span in e["message"]["spans"]
                    if span["is_primary"] and span["file_name"] == "src/lib.rs"
                }
                require(
                    proc.returncode == 101 and primary(run) & messages,
                    "different client error",
                )


def reject(data, mutate):
    bad = copy.deepcopy(data)
    mutate(bad)
    try:
        validate(bad)
    except (ValueError, KeyError, StopIteration, IndexError):
        return
    raise AssertionError("accepted altered record")


def test_dispatch(data):
    validate(data, complete=True)
    for p in data["profiles"]:
        active = "fast" in p["features"]
        rescue = "rescue" in p["features"]
        for edit in itertools.product((0, 1), repeat=3):
            selection = {i for i, b in enumerate(edit) if b}
            expected_failure = active and edit[0] and edit[1] and not (rescue and edit[2])
            status = next(c["status"] for c in p["cells"] if contains(c["guard"], selection))
            require(
                status == ("fail" if expected_failure else "pass"),
                "masked failure not accounted for",
            )
        require(
            [a["paths"] for a in p["minimal_failures"]] == ([[0, 1]] if active else []),
            "failure frontier",
        )
        require(
            [a["paths"] for a in p["minimal_rollbacks"]]
            == ([[0], [1]] if active and not rescue else []),
            "rollback frontier",
        )
    require(len(data["projects"]) == 2, "two failing profiles")
    reject(data, lambda d: d["profiles"][1]["minimal_failures"][0].update(paths=[0, 1, 2]))
    reject(data, lambda d: d["profiles"][1]["minimal_rollbacks"].clear())
    reject(data, lambda d: d["profiles"][1]["cells"][0].update(guard="***"))
    reject(data, lambda d: d["profiles"][1]["controls"].pop())
    reject(data, lambda d: d["profiles"][1].update(failed="0"))
    reject(data, lambda d: d["projects"][0].update(directory="../not-a-case"))
    reject(data, lambda d: d["runs"][0].update(target="unobserved"))
    reject(data, lambda d: d.update(probe="let unrelated=();"))
    if data["evidence_version"] == 3:
        reject(data, lambda d: d["requests"].pop())
        reject(data, lambda d: d["profiles"].pop())
        reject(data, lambda d: d["profiles"][0].update(local=["std"]))
    reject(data, lambda d: d.update(defaults=not d["defaults"]))
    reject(data, lambda d: d["runs"][2].update(resolved=["unexpected"]))
    reject(data, lambda d: d["profiles"][0]["trials"][1].update(lock_from=None))

    def reuse(d):
        p = d["profiles"][0]
        for c in p["controls"] + p["cells"]:
            c.update(run=0)

    reject(data, reuse)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--dispatch", action="store_true")
    parser.add_argument(
        "--expect-requests",
        type=Path,
        help="independent JSON list of ordered target and feature requests",
    )
    parser.add_argument("--replay", action="store_true", help="Compile trusted local projects")
    args = parser.parse_args()
    requests = json.loads(args.expect_requests.read_text()) if args.expect_requests else None
    data = validate(json.loads((args.report / "report.json").read_text()), requests=requests)
    if args.dispatch:
        test_dispatch(data)
    if args.replay:
        replay(args.report.resolve(), data)
    print(
        "Verified the recorded partition for",
        data["package"],
        "across",
        len(data["profiles"]),
        "configurations.",
        sum(len(p["controls"]) for p in data["profiles"]),
        "ordinary selections checked.",
        sum(int(p["unresolved"]) for p in data["profiles"]),
        "configuration and edit combinations unresolved.",
    )
