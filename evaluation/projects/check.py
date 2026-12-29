"""Reconstruct each whole-project verdict from every control and guarded fact."""

import json
import re
from statistics import median

from control import CHECK, features, groups
from inputs import CASES, HERE, dependencies, digest, key, members, plan_for, require
from verify import validate

ARMS = ["hack", "branchline", "grouped"]


def read(path):
    return json.loads(path.read_text())


def order(index):
    return ARMS[index:] + ARMS[:index]


def cost(calls):
    totals = {}
    for name in ("cpu", "wall"):
        times = [call[name] for call in calls]
        require(
            times and all(type(n) in (float, int) and 0 < n < 1_000_000 for n in times),
            "invalid duration",
        )
        totals[name] = sum(times)
    return totals


def request(case, cmd):
    require(
        all(cmd.count(a) == 1 for a in (*CHECK, "--no-default-features")), f"unexpected check {cmd}"
    )
    extra = [a for a in cmd if a not in (*CHECK, "--no-default-features")]
    if extra[:2] == ["--manifest-path", "Cargo.toml"]:
        extra = extra[2:]
    require(
        not extra or (len(extra) == 2 and extra[0] == "--features"), f"unexpected arguments {extra}"
    )
    values = extra[1].split(",") if extra else []
    require(len(set(values)) == len(values) and set(values) <= set(case["flags"]), "invalid flag")
    return sum(1 << case["flags"].index(f) for f in values)


def verdict(case, mask, resolution, build):
    artifacts = {}
    codes = set()
    for event in build["events"]:
        role = event["role"]
        if "error" in event:
            require(
                role == "client" and re.fullmatch(r"E\d{4}", event["error"]), "unclassified error"
            )
            codes.add(event["error"])
        else:
            require(
                role in ("root", "client", "api") and role not in artifacts, "ambiguous Cargo units"
            )
            artifacts[role] = tuple(event["features"])
    client, api = resolution
    require(artifacts.get("api") == api, "wrong resolved API features")
    if build["success"] is True:
        require(
            not codes
            and artifacts.get("client") == client
            and artifacts.get("root") == tuple(features(case, mask)),
            "wrong features or diagnostic on a successful build",
        )
    else:
        require(
            build["success"] is False and codes and set(artifacts) == {"api"},
            "missing client failure",
        )
        compiler = build.get("compiler") or {}
        (dependency,) = [e["file"] for e in build["events"] if e["role"] == "api"]
        require(
            compiler.get("name") == case["client"].replace("-", "_")
            and compiler.get("features") == list(client)
            and compiler.get("api") == dependency
            and re.fullmatch(r"[0-9a-f]{16}", compiler.get("unit", "")),
            "failed client unit differs from scheduled resolution",
        )
    return sorted(codes)


def control(case, arm, mapping, records):
    require(len(records) == len(mapping) == len(case["versions"]), "missing control revision")
    rows = []
    for ri, calls in enumerate(records):
        resolutions, owners = groups(case, ri, mapping[ri])
        expected = set(range(len(owners))) if arm == "hack" else set(owners)
        require(len(calls) == (1 if arm == "hack" else len(expected)), "unexpected control calls")
        indexed = {}
        failed_units = set()
        for call in calls:
            require(
                len(call["schedule"]) == len(call["builds"]) > 0
                and (arm == "hack" or len(call["builds"]) == 1),
                "missing build or schedule",
            )
            failed = False
            for cmd, event in zip(call["schedule"], call["builds"], strict=True):
                m = request(case, cmd)
                require(m in expected and m not in indexed, "duplicate or unexpected control build")
                indexed[m] = verdict(case, m, resolutions[m], event)
                if indexed[m]:
                    unit = event["compiler"]["unit"]
                    require(unit not in failed_units, "duplicate failed compiler unit")
                    failed_units.add(unit)
                    failed = True
            require(call["exit"] in ((1, 101) if failed else (0,)), "control exit mismatch")
        require(set(indexed) == expected, "missing builds")
        rows.append([indexed[m if arm == "hack" else owner] for m, owner in enumerate(owners)])
    return rows, cost([call for revision in records for call in revision])


def branchline(root, case, mapping, evidence, metadata, execute):
    path = root / "report.json"
    report = read(path)
    require(
        evidence["report"] == digest(path) and report["exit"] == evidence["exit"] in (0, 1),
        "changed report or exit code",
    )
    require(report["toolchain"] == metadata["toolchain"], "different compiler")
    plan = plan_for(case)
    require(
        report["family"]["plan"] == plan
        and report["mode"]["share_features"]
        and not any(
            report["mode"][k]
            for k in ("online", "cargo_incremental", "audit", "direct", "attribute")
        )
        and report["inputs"]
        == dict(
            clients=[dict(project="../../" + plan["consumers"][0]["project"]["path"], source=None)],
            revisions=["../../" + r["path"] for r in plan["revisions"]],
        ),
        "unexpected study plan, flags or input paths",
    )
    validate(root, [], execute)
    nodes = report["family"]["decision_nodes"]

    def matches(label, mask):
        while label >= 2:
            node = nodes[label - 2]
            label = node["on" if mask & (1 << node["var"]) else "off"]
        return label == 1

    results = [None] * len(mapping)
    direct = set()
    for world in report["study"]["worlds"]:
        ri = world["revision"]
        version = case["versions"][ri]
        edge = f"{case['client']} {case['version']} -> {case['api'].replace('-', '_')} ({case['api']} {version})"
        resolutions, _ = groups(case, ri, mapping[ri])
        rows = []
        for mask, (client, api) in enumerate(resolutions):
            (fact,) = [f for f in world["facts"] if matches(f["guard"], mask)]
            require(
                fact["kind"] in ("features", "direct") and fact["status"] in ("pass", "fail"),
                "unresolved project or unverified projection",
            )
            run = report["runs"][fact["run"]]
            direct.add(run["id"])
            require(
                run["dependency_edge"] == edge
                and sorted(run["resolved"]) == list(api)
                and sorted(run["feature_closure"]["resolved"]) == list(client),
                "different active path or feature sets",
            )
            codes = sorted({d["code"] for d in run["diagnostics"]})
            require((fact["status"] == "fail") == bool(codes), "inconsistent downstream diagnostic")
            rows.append(codes)
        results[ri] = rows
    require(
        direct == {r["id"] for r in report["runs"] if r["role"] == "direct"}, "unbound direct check"
    )
    return results, cost([evidence]), report["counts"], len(direct)


def trial(root, case, i, mapping, metadata, execute=False):
    dest = root / f"trial-{i}"
    data = read(dest / "measurements.json")
    require(data["order"] == order(i), "arm order changed")
    evidence = data["arms"]
    require(set(evidence) == set(ARMS), "missing study arm")
    builds, timing, counts, representatives = branchline(
        dest / "analysis", case, mapping, evidence["branchline"], metadata, execute
    )
    costs = {"branchline": timing}
    for arm in ("hack", "grouped"):
        answers, costs[arm] = control(case, arm, mapping, evidence[arm])
        require(builds == answers, "different per-mask diagnostics or pass/fail for " + arm)
    failures = [sum(bool(codes) for codes in row) for row in builds]
    expected = [0, 8, 0] if case["client"] == "prost-reflect" else [0, 0]
    require(
        failures == expected
        and all(codes == ["E0603"] for row in builds for codes in row if codes),
        "wrong failure history or diagnostic",
    )
    requested = sum(map(len, builds))
    effective = sum(len(set(groups(case, ri, record)[1])) for ri, record in enumerate(mapping))
    regressed = sum(
        not before and bool(after)
        for version in builds[1:]
        for before, after in zip(builds[0], version, strict=True)
    )
    require(
        counts["classified"] == counts["builds"] == requested
        and counts["regressions"] == regressed
        and not counts["unresolved_comparisons"]
        and not counts["unknown_builds"],
        "incomplete coverage",
    )
    return dict(
        requests=requested,
        failures_per_revision=failures,
        effective=effective,
        regressions=regressed,
        representatives=representatives,
        cargo_checks=counts["cargo_checks"],
        costs=costs,
        measurements=digest(dest / "measurements.json"),
    )


def inspect(root, name, *, quick=False, local=False, execute=False):
    case = CASES[name]
    metadata = read(root / "metadata.json")
    mapping = read(root / "graph.json")
    require(
        read(root / "plan.json") == plan_for(case)
        and metadata["packages"] == digest(HERE / "packages.json")
        and metadata["cases"] == digest(HERE / "cases.json")
        and metadata["graph"] == digest(root / "graph.json")
        and metadata["case"] == name
        and metadata["quick"] is quick
        and metadata["vendor_smoke"] is local
        and metadata["hack"] == "cargo-hack 0.6.39",
        "input identity, mode or control version mismatch",
    )
    require(
        set(metadata["sources"]["inputs"]) == {key(r) for r in members(case)}
        and set(metadata["sources"]["vendor"]) == {key(r) for r in dependencies(case)}
        and all(
            re.fullmatch("[0-9a-f]{64}", s)
            for g in metadata["sources"].values()
            for s in g.values()
        ),
        "unexpected input inventory",
    )
    n = 1 if quick else 3
    require(
        {p.name for p in root.glob("trial-*")} == {f"trial-{i}" for i in range(n)},
        "unexpected trial inventory",
    )
    rows = [trial(root, case, i, mapping, metadata, execute) for i in range(n)]
    model = {k: v for k, v in rows[0].items() if k not in ("costs", "measurements")}
    require(all(all(row[k] == v for k, v in model.items()) for row in rows), "changing coverage")
    cpu = {k: [row["costs"][k]["cpu"] for row in rows] for k in ARMS}
    ratios = {
        a: [x / y for x, y in zip(cpu[a], cpu["branchline"], strict=True)]
        for a in ("hack", "grouped")
    }
    return dict(
        case=name,
        trials=n,
        **model,
        cpu_seconds={k: median(v) for k, v in cpu.items()},
        per_cpu_hour={k: model["requests"] * 3600 / median(v) for k, v in cpu.items()},
        effective_per_cpu_hour={k: model["effective"] * 3600 / median(v) for k, v in cpu.items()},
        speedup={a: dict(median=median(t), low=min(t), high=max(t)) for a, t in ratios.items()},
        raw=rows,
        metadata=digest(root / "metadata.json"),
    )
