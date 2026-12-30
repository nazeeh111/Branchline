#!/usr/bin/env python3
"""Independently verify file-selection coverage, minimality, controls and replays."""

import argparse
import copy
import itertools
import json
import os
import subprocess
import tempfile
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


def ordinary(e, f):
    require(e["status"] == f["status"] and e["resolved"] == f["resolved"], "different verdicts")
    if e["status"] == "fail":

        def diagnostics(run):
            return {
                tuple(d[k] for k in ("code", "label", "message"))
                for d in run["diagnostics"]
                if d["query"] == 0
            }

        require(diagnostics(e) & diagnostics(f), "missing ordinary diagnostic")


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


def validate(data, *, complete=False):
    require(data["schema"] == "branchline-isolate/1", "schema")
    files = data["edits"]
    n = len(files)
    full = frozenset(range(n))
    require(0 < n <= 512 and data["selections"] == str(1 << n), "width or decimal count")
    names = [e["path"] for e in files]
    require(names == sorted(set(names)), "file names not unique")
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
            and r["revision"] == "overlay",
            "wrong run context",
        )
        require(
            r["wrapper"] == (kind == "batch") or r["status"] == "unknown", "wrong compiler mode"
        )
        return r

    for p in data["profiles"]:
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
                p[field] == controls.get(pt, {"status": "unknown"})["status"], "incorrect endpoint"
            )
        regions = []
        for cell in p["cells"]:
            key = cell["guard"]
            point = paths(cell["selected"], n)
            require(contains(key, point), "uncovered representative")
            reads = cell["inputs"]
            r = run(cell["run"], "batch" if reads else "isolate-control", p)
            require(r["status"] == cell["status"], "changed status")
            if reads:
                require(
                    data["driver"]
                    and set(reads) == {"text", "binary", "present", "missing", "missing_library"}
                    and "src/lib.rs" in reads["text"],
                    "missing inputs",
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
                active = set(reads["text"] + reads["binary"])
                require(
                    not (active | set(reads["present"])) & set(reads["missing"]),
                    "contradictory reads",
                )
                if cell["status"] == "pass":
                    require(
                        r["compiler_reads"]
                        and all(x["query"] == 0 and x["client"] == 0 for x in r["compiler_reads"]),
                        "no successful rustc query",
                    )
                elif cell["status"] == "fail":
                    require(point in controls, "no ordinary failing replay")
                    ordinary(r, controls[point])
                else:
                    raise ValueError("transferred opaque result")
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
            regions.append((key, r["status"]))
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
                        and controls[s]["status"]
                        == ("pass" if bool(rollback) == (group == selected) else "fail"),
                        "incorrect control",
                    )
            missing += len(candidates - found)
        require(p["controls_missing"] == missing, "dropped certified combination")
    for case in data["projects"]:
        if not case["confirmed"]:
            continue
        pi, fi = case["profile"], case["failure"]
        require(case["directory"] == f"cases/p{pi + 1}-{fi + 1}", "unexpected project path")
        p = data["profiles"][pi]
        item = p["minimal_failures"][fi]
        base = next(c["run"] for c in p["controls"] if not c["selected"])
        require([a["side"] for a in case["attempts"]] == ["before", "break"], "incomplete replay")
        for a, control in zip(case["attempts"], [base, item["check"]], strict=True):
            ordinary(run(a["run"], "isolate-project", p), runs[control])
    code = (
        4
        if any(p["disagreement"] for p in data["profiles"])
        else 1
        if any(p["baseline"] == "pass" and int(p["failed"]) for p in data["profiles"])
        else 3
        if any(
            int(p["unresolved"])
            or p["baseline"] != "pass"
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
            cmd = ["cargo", "check", "--lib", "--locked", "--offline", "--message-format=json"]
            if p["target"] != "host":
                cmd += ["--target", p["target"]]
            with tempfile.TemporaryDirectory(prefix="replay selection ") as tmp:
                env = dict(
                    os.environ,
                    CARGO_TARGET_DIR=tmp,
                    CARGO_BUILD_BUILD_DIR=tmp,
                    RUSTC_WRAPPER="",
                    RUSTC_WORKSPACE_WRAPPER="",
                )
                proc = subprocess.run(
                    cmd, cwd=path, env=env, text=True, capture_output=True, timeout=600
                )
            run = data["runs"][attempt["run"]]
            if run["status"] == "pass":
                require(proc.returncode == 0, proc.stderr[-640:])
            else:
                errors = [json.loads(s) for s in proc.stdout.splitlines()]
                messages = {
                    e["message"]["message"]
                    for e in errors
                    if e["reason"] == "compiler-message"
                    and e["message"]["level"] == "error"
                    and Path(e["manifest_path"]).parent == path
                }
                require(
                    proc.returncode == 101
                    and any(d["message"] in messages for d in run["diagnostics"]),
                    "different client error",
                )


def reject(data, mutate):
    bad = copy.deepcopy(data)
    mutate(bad)
    try:
        validate(bad)
    except (ValueError, KeyError, StopIteration):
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--dispatch", action="store_true")
    parser.add_argument("--replay", action="store_true", help="Compile trusted local projects")
    args = parser.parse_args()
    data = validate(json.loads((args.report / "report.json").read_text()))
    if args.dispatch:
        test_dispatch(data)
    if args.replay:
        replay(args.report.resolve(), data)
    print(
        "Verified",
        data["package"],
        len(data["profiles"]),
        "configurations with",
        data["selections"],
        "selections each",
    )
