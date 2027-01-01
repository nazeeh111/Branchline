"""Validate and independently replay preflight decisions for full downstream libraries."""

import json
import os
import re
import subprocess
import tempfile
import tomllib
from collections import Counter
from pathlib import Path

from sources import bind, restore, selection, snapshot, variable
from verify import check_edits, identity, raw_identity, require

REQUEST = ("items", "client", "target", "local", "requested", "revision")
RESOLUTION = ("resolved", "dependency_edge")


def errors(run):
    return Counter((identity(d), d.get("source_path")) for d in run["diagnostics"])


def control_for(data, comparison, goal):
    clients = comparison["family"]["plan"]["consumers"]
    i = goal["client"]
    row = data["comparisons"][i]
    project = clients[i].get("project")
    flags = comparison["family"]["plan"]["features"]
    active = row["features"]
    mask = sum(1 << n for n, flag in enumerate(flags) if flag in active)
    run = comparison["runs"][goal["reference"]]
    require(
        goal["mask"] == mask
        and run["id"] == goal["reference"]
        and run["role"] in ("direct", "audit")
        and not run["wrapper"]
        and run["compiler_parent"] is None
        and run["client"] == i
        and run["revision"] == "candidate"
        and run["target"] == row["target"]
        and run["local"] == active
        and run["status"] == ("fail" if row["regressed"] else "pass")
        and not row["still_failing"]
        and not row["unresolved"],
        "unbound candidate observation",
    )
    pkgs = [p for p in tomllib.loads(goal["lock"])["package"] if "source" not in p]
    (lib,) = [p for p in pkgs if p["name"] == data["package"]]
    if project:
        (downstream,) = [p for p in pkgs if p["name"] == project["package"]]
        require(
            not run["items"]
            and not run["requested"]
            and run["dependency_edge"]
            and run["dependency_edge"].startswith(
                f"{downstream['name']} {downstream['version']} -> "
            )
            and run["dependency_edge"].endswith(f" ({lib['name']} {lib['version']})")
            and (run["status"] == "pass" or run["diagnostics"])
            and all(d["query"] is None for d in run["diagnostics"]),
            "lost active normal dependency or downstream error",
        )
    else:
        require(
            len(run["items"]) == 1 and not run["dependency_edge"], "expected a generated caller"
        )
    return run


def trial(run, slot, role, control):
    require(
        run["id"] == slot
        and run["role"] == role
        and not run["wrapper"]
        and run["compiler_parent"] is None
        and all(run[k] == control[k] for k in REQUEST)
        and run["status"] in ("pass", "fail", "unknown")
        and (run["status"] == "unknown" or all(run[k] == control[k] for k in RESOLUTION))
        and (run["status"] != "fail" or run["diagnostics"])
        and (run["status"] != "pass" or not run["diagnostics"]),
        "different check inputs or outcome",
    )


def verify_conflict(search, refs, complete, solution):
    item = search.get("conflict")
    if not complete or solution is not None:
        require(item is None, "incomplete family claimed incompatible")
        return
    require(item, "missing incompatible client set")
    ids = set(item["clients"])
    protected = {r["client"] for r in refs}
    require(ids and ids <= protected and item["clients"] == sorted(ids), "invalid conflict members")
    # Cover every intervention, including the empty one, with an actual
    # failure in this group. Omitted trials after a blocker are never passes.
    outcomes = {(): {r["client"]: r["status"] for r in refs}}
    for attempt in search["attempts"]:
        runs = [search["runs"][i] for i in attempt["trials"]]
        outcomes[tuple(attempt["edits"])] = {r["client"]: r["status"] for r in runs}
    removable = set()
    for state in outcomes.values():
        require(any(state.get(i) == "fail" for i in ids), "uncovered rollback in conflict")
    for test in item["relaxations"]:
        i = test["without"]
        state = outcomes.get(tuple(test["edits"]), {})
        require(
            i in ids
            and i not in removable
            and state.get(i) == "fail"
            and all(state.get(j) == "pass" for j in ids - {i}),
            "unproved conflict witness",
        )
        removable.add(i)
    require(item["minimal"] == (ids == removable), "wrong conflict minimality")


def verify_search(root, d, comparison, compile_projects):
    search = d.get("search")
    union = d.get("combined") or {}
    require(
        not d["traces"] and not d["automatic"] and not d["supplied"], "unexpected synthetic traces"
    )
    if not search:
        require(not union.get("file") and not union.get("minimal"), "no downstream evidence")
        return None, set()
    require(
        comparison["exit"] == d["exit"] == 1
        and d["regressions"]
        and not d["unresolved"]
        and not comparison["study"]["disagreements"]
        and not d["discovery"]["partial"]
        and not comparison["study"]["skipped_audits"]
        and all(search[k] == comparison["toolchain"][k] for k in ("rustc", "cargo")),
        "invalid search prerequisites",
    )
    basis = search["basis"]
    width = len(basis)
    require(0 < width <= 512, "selection width")
    before = snapshot(root / "inputs/before")
    after = snapshot(root / "inputs/after")
    frozen = sorted(
        k for k in before.keys() | after.keys() if not variable(k) and before.get(k) != after.get(k)
    )
    check_edits(basis, "items")
    bind({"edits": basis, "frozen": frozen}, before, after)
    goals = search["goals"]
    rows = d["comparisons"]
    expected = sorted(
        (i for i, r in enumerate(rows) if not r["still_failing"]),
        key=lambda i: not rows[i]["regressed"],
    )
    require(
        [g["client"] for g in goals] == expected and all(not g["trials"] for g in goals),
        "downstream coverage changed",
    )
    refs = [control_for(d, comparison, g) for g in goals]
    if union.get("goals"):
        require(
            {g["client"]: (g["mask"], g["lock"], g["reference"]) for g in goals}
            == {g["client"]: (g["mask"], g["lock"], g["reference"]) for g in union["goals"]},
            "search and controls disagree",
        )
    runs = search["runs"]
    require(0 < len(runs) <= d["trace_budget"], "budget")
    outcomes = {frozenset(): "fail"}
    pos = 0
    for attempt in search["attempts"]:
        edits = attempt["edits"]
        key = frozenset(edits)
        require(
            key not in outcomes and edits == sorted(key) and key <= set(range(width)),
            "duplicate or invalid intervention",
        )
        ids = attempt["trials"]
        require(
            0 < len(ids) <= len(goals)
            and ids == list(range(pos, pos + len(ids)))
            and ids[-1] < len(runs),
            "search ordering",
        )
        pos += len(ids)
        statuses = []
        for j, index in enumerate(ids):
            run = runs[index]
            trial(run, index, "preflight-search", refs[j])
            statuses.append(run["status"])
        require("fail" not in statuses[:-1], "continued past blocker")
        failed = statuses[-1] == "fail"
        require(
            failed or len(ids) == len(goals) or pos == d["trace_budget"],
            "stopped before checking all goals",
        )
        status = (
            "fail"
            if failed
            else ("unknown" if "unknown" in statuses or len(ids) < len(goals) else "pass")
        )
        require(
            attempt["blocker"] == (ids[-1] if failed else None) and attempt["status"] == status,
            "unsupported subset verdict",
        )
        outcomes[key] = status
        if compile_projects:
            # Repeat every conclusive observation in fresh targets, including
            # each blocker behind a minimality or impossibility claim.
            selected = selection(before, after, basis, set(range(width)) - key, True)
            with tempfile.TemporaryDirectory(prefix="independent subset ") as folder:
                tmp = Path(folder).resolve()
                restore(tmp / "api", selected)
                for j, index in enumerate(ids):
                    if runs[index]["status"] != "unknown":
                        cargo_check(root, tmp, comparison, goals[j]["lock"], runs[index])
                require(snapshot(tmp / "api") == selected, "search mutated candidate")
    require(pos == len(runs), "extra search checks")
    complete = len(outcomes) == (1 << width) and "unknown" not in outcomes.values()
    require(search["complete"] == complete, "incorrect search coverage")
    solution = search["solution"]
    verify_conflict(search, refs, complete, solution)
    if solution is None:
        require(
            "pass" not in outcomes.values() and not union.get("file") and not union.get("minimal"),
            "unsupported solution",
        )
        return basis, set()
    chosen = set(solution)
    require(
        solution == sorted(chosen)
        and outcomes.get(frozenset(chosen)) == "pass"
        and (not union.get("file") or union["edits"] == solution),
        "chosen selection has no passing evidence",
    )
    rejected = sum(1 for key, v in outcomes.items() if key < chosen and v == "fail")
    require(
        union["rejected_subsets"] == rejected
        and union["minimal"] == (bool(union.get("file")) and rejected + 1 == 1 << len(chosen)),
        "unsupported minimality",
    )
    return basis, chosen


def manifest(project, run, package):
    text = (
        '[workspace]\n[package]\nname="branchline_subject"\nversion="0.0.0"\nedition="2021"\npublish=false\n'
        '[dependencies]\nclient={path="../downstream",package='
        + json.dumps(project["package"])
        + ",default-features="
        + json.dumps(project["default_features"])
        + "}\n[patch.crates-io]\n"
        + json.dumps(package)
        + '={path="../api"}\n[features]\n'
    )
    for flag in run["local"]:
        text += json.dumps(flag) + "=[" + json.dumps("client/" + flag) + "]\n"
    return text


def cargo_check(root, tmp, comparison, lock, run, *, client_override=None):
    plan = comparison["family"]["plan"]
    project = plan["consumers"][run["client"]]["project"]
    require(re.fullmatch("inputs/client-[0-9]{3}", project["path"]), "client path")
    client = snapshot(root / project["path"]) if client_override is None else client_override
    with tempfile.TemporaryDirectory(prefix="client ", dir=tmp) as work:
        folder = Path(work).resolve()
        dst = folder / "downstream"
        restore(dst, client)
        caller = folder / "harness"
        (caller / "src").mkdir(parents=True)
        (caller / "src/lib.rs").write_text("")
        toml = manifest(project, run, plan["package"]).replace('path="../api"', 'path="../../api"')
        (caller / "Cargo.toml").write_text(toml)
        frozen = caller / "Cargo.lock"
        frozen.write_text(lock)
        target = run["target"]
        if target == "host":
            (target,) = [
                s[6:]
                for s in comparison["toolchain"]["rustc"].splitlines()
                if s.startswith("host: ")
            ]
        require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.+-]*", target), "bad target")
        env = dict(
            os.environ,
            CARGO_ENCODED_RUSTFLAGS="",
            CARGO_TARGET_DIR=str(folder / "build"),
            CARGO_BUILD_BUILD_DIR=str(folder / "build"),
            RUSTC_WRAPPER="",
            RUSTC_WORKSPACE_WRAPPER="",
            CARGO_NET_OFFLINE="true",
        )
        for k in (
            "CARGO_BUILD_TARGET",
            "RUSTFLAGS",
            "CARGO_RESOLVER_LOCKFILE_PATH",
            "BRANCHLINE_INPUT_ROOT",
            "BRANCHLINE_INPUT_LOG",
        ):
            env.pop(k, None)
        flags = ["--no-default-features", "--locked", "--offline"]
        if run["local"]:
            flags.extend(["--features", ",".join(run["local"])])

        def cargo(*args):
            return subprocess.run(
                [
                    "cargo",
                    "--config",
                    "resolver.lockfile-path=" + json.dumps(str(frozen)),
                    *args,
                    *flags,
                ],
                cwd=caller,
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
            )

        api = tmp / "api"
        meta = cargo("metadata", "--format-version", "1", "--filter-platform", target)
        require(meta.returncode == 0, meta.stderr[-500:])
        doc = json.loads(meta.stdout)

        def package(directory):
            (item,) = [p for p in doc["packages"] if Path(p["manifest_path"]).parent == directory]
            return item

        down, lib = package(dst), package(api)
        (node,) = [item for item in doc["resolve"]["nodes"] if item["id"] == down["id"]]
        edges = [
            edge["name"]
            for edge in node["deps"]
            if edge["pkg"] == lib["id"] and any(k["kind"] is None for k in edge["dep_kinds"])
        ]
        require(
            any(
                run["dependency_edge"]
                == f"{down['name']} {down['version']} -> {edge} ({lib['name']} {lib['version']})"
                for edge in edges
            ),
            "metadata dependency alias",
        )
        tree = cargo(
            "tree",
            "--target",
            target,
            "--depth",
            "2",
            "--prefix",
            "depth",
            "--edges",
            "normal",
            "--no-dedupe",
            "--format",
            "{p}",
        )
        lines = tree.stdout.splitlines()
        require(
            tree.returncode == 0
            and f"1{down['name']} v{down['version']} ({dst})" in lines
            and f"2{lib['name']} v{lib['version']} ({api})" in lines,
            "inactive normal dependency",
        )
        proc = cargo("check", "--target", target, "--lib", "--message-format=json")
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        require(frozen.read_text() == lock and snapshot(dst) == client, "changed project inputs")
        require(events and events[-1]["reason"] == "build-finished", "missing Cargo result")
        units = [
            e
            for e in events
            if e["reason"] in ("compiler-message", "compiler-artifact")
            and e["target"]["kind"][0] in ("rlib", "lib")
        ]
        (artifact,) = [
            e
            for e in units
            if e["reason"] == "compiler-artifact" and Path(e["manifest_path"]).parent == api
        ]
        require(
            not artifact["fresh"] and sorted(artifact["features"]) == run["resolved"],
            "different dependency features",
        )
        if run["status"] == "pass":
            require(
                proc.returncode == 0
                and events[-1]["success"]
                and any(
                    e["reason"] == "compiler-artifact"
                    and not e["fresh"]
                    and Path(e["manifest_path"]).parent == dst
                    for e in units
                ),
                "downstream did not compile",
            )
            return
        require(
            run["status"] == "fail" and proc.returncode == 101 and not events[-1]["success"],
            "missing downstream failure",
        )
        observed = Counter()
        for event in units:
            if event["reason"] != "compiler-message" or Path(event["manifest_path"]).parent != dst:
                continue
            m = event["message"]
            if m["level"] != "error" or not m.get("code"):
                continue
            span = next((s for s in m["spans"] if s["is_primary"]), None)
            if span is None:
                continue
            path = Path(span["file_name"])
            loc = path.relative_to(dst).as_posix() if path.is_relative_to(dst) else None
            key = list(raw_identity(m, span))
            key[3] = path.name
            observed[tuple(key), loc] += 1
        require(observed and observed == errors(run), "different downstream diagnostics")
