#!/usr/bin/env python3
"""Independently verify file-selection coverage, minimality, controls and replays."""

import argparse
import copy
import itertools
import json
import os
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
            not r["local"] and trial["result"] == outcome(r) and trial["lock_from"] == anchor,
            "wrong eligibility or lock binding",
        )
        bindings[i] = paths(trial["selected"], n)
        used.add(i)
        if role == "isolate-control":
            ordinary_ids.add(i)
        if outcome(r) != "unknown" and not p["disagreement"]:
            if anchor is None:
                require(
                    role == "isolate-control" and p["lock"] is not None, "no ordinary resolution"
                )
                anchor = i
            require(r["resolved"] == p["resolved"], "feature drift")
    require(
        ordinary_ids == {c["run"] for c in p["controls"]}
        and len(ordinary_ids) == len(p["controls"]),
        "missing, repeated or unused ordinary trial",
    )
    for item in p["controls"] + p["cells"]:
        require(bindings.get(item["run"]) == paths(item["selected"], n), "selection mismatch")
    require(len({c["run"] for c in p["cells"]}) == len(p["cells"]), "repeated representative")
    if not p["disagreement"]:
        require((anchor is None) == (p["lock"] is None) == (p["resolved"] is None), "lock origin")


def ordinary(e, f):
    require(
        outcome(e) == outcome(f) and (outcome(e) == "unknown" or e["resolved"] == f["resolved"]),
        "different verdicts",
    )
    if outcome(e) == "fail":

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
    require(data["evidence_version"] == 2, "missing trial log")
    mode = data["source_mode"]
    require(
        mode in ("file-loader", "dep-info", "direct") and data["driver"] == (mode == "file-loader"),
        "compiler mode",
    )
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

    used = set()
    for p in data["profiles"]:
        verify_profile(data, p, run, n, used)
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
            r = run(cell["run"], "batch" if reads and data["driver"] else "isolate-control", p)
            require(outcome(r) == cell["status"], "changed status")
            require(not reads or point in controls, "missing representative control")
            if reads:
                kinds = {"text", "binary", "present", "missing", "missing_library"}
                if mode == "dep-info":
                    require(
                        set(reads) == kinds | {"dependencies"}
                        and not any(reads[k] for k in kinds)
                        and "src/lib.rs" in reads["dependencies"]
                        and controls.get(point) == r
                        and cell["status"] != "unknown",
                        "invalid Cargo dependencies",
                    )
                else:
                    require(
                        mode == "file-loader"
                        and set(reads) == kinds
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
                active = set(reads["text"] + reads["binary"] + reads.get("dependencies", []))
                require(
                    not (active | set(reads["present"])) & set(reads["missing"]),
                    "contradictory reads",
                )
                if mode == "dep-info":
                    ordinary(r, controls[point])
                elif cell["status"] == "pass":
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
    seen_projects = set()
    for case in data["projects"]:
        key = (case["profile"], case["failure"])
        require(key not in seen_projects and data["export"], "duplicate or unwanted project")
        seen_projects.add(key)
        for attempt in case["attempts"]:
            require(attempt["run"] == len(used), "duplicate or out of order replay")
            used.add(attempt["run"])
            run(attempt["run"], "isolate-project", data["profiles"][case["profile"]])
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
                    (
                        (e["message"].get("code") or {}).get("code"),
                        e["message"]["message"],
                        span.get("label") or "",
                        span["line_start"],
                        span["column_start"],
                    )
                    for e in errors
                    if e["reason"] == "compiler-message"
                    and e["message"]["level"] == "error"
                    and Path(e["manifest_path"]).parent == path
                    for span in e["message"]["spans"]
                    if span["is_primary"] and span["file_name"] == "src/lib.rs"
                }
                require(
                    proc.returncode == 101
                    and any(
                        (d["code"], d["message"], d["label"], d["line"], d["column"]) in messages
                        for d in run["diagnostics"]
                        if d["query"] == 0
                    ),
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
    reject(data, lambda d: d.update(probe="let unrelated=();"))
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
