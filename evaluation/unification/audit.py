#!/usr/bin/env python3
"""Reconstruct the two registry searches from their pinned raw records, offline."""

import argparse
import json
import tempfile
import tomllib
from collections import Counter
from pathlib import Path

import asof
import build
import catalog
import control_inputs
import interaction
import registry
import survey
import survey_build
from other_causes import CASES, packages, subset
from resolve import HERE, HOST, candidates, identity, require
from snapshot import ARCHIVES, sha, unpack
from verify import validate

DIGESTS = {
    "migrations": "9562eb85a7724294774e1aa4eb4f5687bd9cb92da15416fb617c477f405297d8",
    "cargo": "52bfa194a84fd9edc4935ed1fb4785592618d703a56df0319a1699b33846f938",
    "history": "91f6aad6d4e0eecf30b8ccc8f5725c3b216211541564f2f3a3a0b80f8d21da3f",
    "checks": "9aea3df896080a99560b30511641ccc4e0d6e60b40abc002f4abbcf6993f4bdf",
    "controls": "2e8cc06926b2cfbc5c4bc03c28689d31a8b43a80b7b5a1f4aaf4ed11f9ab7304",
}


def read(f):
    return json.loads(f.read_text())


def summary(folder):
    data = read(folder / "summary.json")
    require(data["image"] == registry.IMAGE, "different build runtime")
    return data


def observed(d):
    status = d["verdict"]
    if status == "unknown":
        require(d.get("detail") is not None, "missing inconclusive record")
        return
    passed = status == "pass"
    require(
        status in ("fail", "pass")
        and d["exit"] == (0 if passed else 101)
        and d["events"] == [passed]
        and not d["upstream"]
        and bool(d["diagnostics"]) != passed
        and ("client" in d["artifacts"]) == passed
        and ("root" in d["artifacts"]) == passed
        and "api" in d["artifacts"],
        "changed compiler evidence",
    )


def cli(folder, row, expected, original):
    doc = read(folder / "reports/observed/report.json")
    verdict = validate(folder / "reports/observed", [], False)
    require(verdict == read(folder / "replayed.json"), "independent replay mismatch")
    (comparison,) = doc["comparisons"]
    plan = doc["family"]["plan"]
    require(
        plan["package"] == row["after"]["package"]
        and [r["path"] for r in plan["revisions"]]
        == ["source/" + identity(row[s]) for s in ("before", "after")]
        and plan["consumers"][0]["project"]["path"] == "source/" + identity(row["client"])
        and not plan["features"]
        and doc["mode"]["repair"]
        and not doc["mode"]["online"]
        and comparison[expected]["count"] == 1,
        "different CLI inputs or decision",
    )
    if expected != "regressed":
        require(not comparison["witnesses"], "spurious failure")
        return None
    (w,) = comparison["witnesses"]
    diag = w["diagnostic"]
    require(
        any(
            all(r[k] == diag[k] for k in ("line", "column", "code", "message"))
            and Path(r["file"]).name == diag["file"]
            for r in original["diagnostics"]
        ),
        "CLI diagnostic disagrees with the original trial",
    )
    return w.get("feature_repair", {}).get("request")


def exploratory(root, checks):
    first = Counter()
    for shard in range(4):
        folder = root / f"shared-feature-{shard}"
        table = summary(folder)["cases"]
        subset = build.verify(root / f"resolved-{shard}", shard)
        entries = checks / f"verified-{shard}"
        proof = summary(entries)["results"]
        require(
            [n for n, *_ in table] == [n for n, *_ in subset] == [x["index"] for x in proof],
            "lost a client from the first cohort",
        )
        for (n, row, decision, locks), item, pair in zip(subset, table, proof, strict=True):
            dest = folder / f"{n:03d}"
            case = read(dest / "record.json")
            results = case["results"]
            for phase in build.PHASES:
                observed(results[phase])
            for side in ("before", "after"):
                require(
                    (dest / side / "Cargo.lock").read_bytes()
                    == (locks / (side + ".lock")).read_bytes(),
                    "original lock drift",
                )
            for f in ("Cargo.toml", "Cargo.lock"):
                require(
                    (dest / "after" / f).read_bytes() == (dest / "withdraw" / f).read_bytes(),
                    "original graph not restored",
                )
            status = build.classify(results, decision)
            require(
                status == item[1] == case["state"] == pair["reference"]
                and case["client"] == pair["client"] == identity(row["client"])
                and len(results["after"]["diagnostics"]) == item[2],
                "first trial changed",
            )
            want = {
                "reproduced": "regressed",
                "retained": "retained",
                "baseline-failed": "unresolved",
                "unknown": "unresolved",
            }[status]
            fix = cli(entries / f"{n:03d}", row, want, results["after"])
            require(
                fix == pair["request"]
                and want == pair["decision"]
                and (not fix or (fix["features"] == ["derive"] and fix["package"] == "serde")),
                "different shared-feature control",
            )
            first[status] += 1
    require(
        first == dict(reproduced=5, retained=8, unknown=1, **{"baseline-failed": 1}),
        "first cohort drift",
    )
    return dict(first)


def survey_checks(history, checks):
    declared = dict(read(HERE / "comparisons.json")["states"])
    cohort = Counter()
    outcomes = {}
    fixes = {}
    for shard in range(survey.SHARDS):
        root = history / f"survey-{shard}"
        cohort.update(v[1] for v in read(root / "states.json"))
        trials = survey_build.cases(root, shard)
        paired = history / f"comparison-{shard}"
        require(
            summary(paired)["cases"] == [[n, declared[n]] for n, *_ in trials],
            "different survey trials",
        )
        rerun = checks / f"follow-{shard}"
        table = summary(rerun)["cases"]
        selected = [n for n, *_ in trials if declared[n] in ("unknown", "incomplete", "candidate")]
        require([v[0] for v in table] == selected, "changed follow-up selection")
        retested = {v[0]: v[1:] for v in table}
        for n, row, d, locks, lost in trials:
            require(n not in outcomes, "duplicate comparison")
            raw = read(paired / f"{n:03d}.json")
            require(
                raw["lost"] == lost
                and raw["shared"] == row["shared"]
                and raw["client"] == identity(row["client"])
                and raw["state"] == declared[n],
                "wrong inputs",
            )
            for r in raw["results"].values():
                observed(r)
            if raw["state"] != "incomplete":
                require(
                    survey_build.decision(row, d, raw["results"]) == declared[n],
                    "invalid initial status",
                )
            if n not in retested:
                outcomes[n] = declared[n]
                continue
            folder = rerun / f"{n:03d}"
            control = read(folder / "target.json")
            for r in control["results"].values():
                observed(r)
                require(r["excluded_host_libraries"] >= 0, "invalid host exclusion count")
            state = survey_build.decision(row, d, control["results"])
            require(
                control["target"] == state
                and control["initial"] == declared[n]
                and control["index"] == n,
                "inconsistent retest",
            )
            if state == "candidate":
                fix = cli(folder, row, "regressed", control["results"]["after"])
                require(retested[n] == ["confirmed", fix], "repair or status drift")
                if fix:
                    fixes[n] = fix
                state = "confirmed"
            else:
                require(retested[n] == [state], "unexpected candidate recheck")
            outcomes[n] = state
    require(
        set(declared) == set(outcomes)
        and cohort == dict(lost=73, unresolved=65, **{"no-library": 9, "no-loss": 63}),
        "changed second cohort",
    )
    require(
        {k: v["features"] for k, v in fixes.items()} == {204: ["fs", "poll"], 205: ["fs"]},
        "wrong minimized Wayland requests",
    )
    return dict(screen=dict(cohort), compiled=dict(Counter(outcomes.values())))


def registry_checks(folder):
    counts = Counter()
    for n in registry.AFFECTED:
        records = folder / f"registry-{n}"
        for client, state in summary(records)["cases"]:
            root = records / client
            data = read(root / "record.json")
            row = candidates()[n]
            if data["successor"]:
                row["client"] = registry.NEXT[str(n)]
            require(
                client == identity(row["client"]) and data["index"] == n, "registry identity drift"
            )
            inputs = {}
            for name, r in data["results"].items():
                observed(r)
                dest = root / name
                inputs[name] = registry.lockfile(dest / "Cargo.lock", row, name)
                require(
                    (dest / "Cargo.toml").read_text()
                    == registry.make_manifest(row, name, inputs[name][0])
                    and r["lock"] == build.digest(dest / "Cargo.lock"),
                    "unexpected registry inputs",
                )
            if not data["successor"]:
                require(
                    inputs["after"] == inputs["request"] == inputs["withdraw"],
                    "changed package set",
                )
            require(
                state == data["state"] == registry.compare(data["results"], data["successor"]),
                "changed pure Cargo verdict",
            )
            counts[state] += 1
    require(counts == {"reproduced": 5, "passes-both": 3}, "incomplete registry-only controls")
    return dict(counts)


def boundaries(history):
    results = {}
    for api, (toolchain, ids) in asof.CASES.items():
        folder = history / ("dated-" + api)
        index = read(folder / "index.json")
        require(all(index[k] == v for k, v in asof.PINS[api].items()), "wrong registry boundary")
        table = []
        for n in ids:
            row = candidates()[n]
            if api == "url":
                for side in ("before", "after"):
                    row[side] = asof.PINS["url"][side]["crate"]
            client = identity(row["client"])
            root = folder / client
            d = read(root / "record.json")
            records = d["results"]
            enabled = api == "serde_with" and n == 23
            expected = "still-enabled" if enabled else "reproduced"
            artifact = {}
            for key in (*build.PHASES, "update"):
                path = root / key
                observation = records[key]
                observed(observation)
                version, artifact[key] = registry.lockfile(path / "Cargo.lock", row, key)
                require(
                    (path / "Cargo.toml").read_text()
                    == asof.manifest(row, version if key == "request" else None)
                    and (path / "src/lib.rs").read_bytes() == b""
                    and build.digest(path / "Cargo.lock") == observation["lock"]
                    and bool(observation["derive_sources"])
                    == ("derive" in observation["artifacts"]["serde"]),
                    "historical lock, request or source changed",
                )
            require(
                artifact["after"]
                == artifact["request"]
                == artifact["withdraw"]
                == artifact["update"]
                and records["after"] == records["update"] == records["withdraw"]
                and registry.compare({k: records[k] for k in build.PHASES}, enabled)
                == ("passes-both" if enabled else "reproduced")
                and d["state"] == expected
                and d["identical_update"]
                and d["toolchain"] == toolchain,
                "changed boundary conclusion",
            )
            table.append([client, expected, True])
        require(
            table == summary(folder)["cases"] and f"host: {HOST}" in summary(folder)["rust"],
            "boundary trial drift",
        )
        results[api] = table
    grid = history / "interaction"
    n = interaction.audit(grid, *interaction.axes(), summary(grid)["cells"])
    require(n == 126, "different controlled graph")
    return results


def other_controls(controls):
    path = HERE / "compiler-edges.json"
    require(
        sha(path.read_bytes())
        == "6561f55c506e8ee856802509e4995da7b5e2ec1e99d6b5eb67b9abffb8c4a21d",
        "different control replay",
    )
    replay = read(path)
    require(replay["cases"].keys() == CASES.keys() == replay["jobs"].keys(), "missing control")
    table = {}
    for name, (_, _, flags) in CASES.items():
        folder = controls / ("explanation-" + name)
        verified = control_inputs.inputs(folder, name)
        control_inputs.validate_edges(
            verified, control_inputs.expected(name), replay["cases"][name]
        )
        results = verified["checks"]
        require(
            results["before"]["status"] == "pass"
            and results["after"]["status"] == "fail"
            and results["after"] == results["withdraw"],
            "alternative controls drift",
        )
        original = packages(folder / "after/Cargo.lock")
        good = []
        for k, row in results.items():
            require(
                (row["status"], row["exit"], bool(row["errors"]))
                in (("pass", 0, False), ("fail", 101, True))
                and row["lock"] == build.digest(folder / k / "Cargo.lock"),
                "wrong alternative verdict",
            )
            if not k.startswith("request-"):
                continue
            require(
                original.items() <= packages(folder / k / "Cargo.lock").items(),
                "changed existing package",
            )
            manifest = tomllib.loads((folder / k / "Cargo.toml").read_text())
            extra = manifest["dependencies"][CASES[name][0]]
            require(
                extra["features"] == row["features"]
                and extra["default-features"] is False
                and set(extra["features"])
                <= set(row["libraries"][summary(folder)["intervention"]]),
                "alternative request was not compiled",
            )
            if row["status"] == "pass":
                good.append(row["features"])
        require(
            [v["features"] for k, v in results.items() if k.startswith("request-")]
            == subset(flags)[1:],
            "incomplete intervention powerset",
        )
        table[name] = good
    require(
        table["ghapi"] == [["form"]]
        and table["cairo-lang-casm"]
        == [["parity-scale-codec", "schemars"], ["serde", "parity-scale-codec", "schemars"]]
        and not table["pavex_session_memory_store"]
        and not table["rasi-mio"],
        "unexpected alternative findings",
    )
    return table


def exported(controls):
    library = read(catalog.DATA)
    expected = {}
    for case in library["cases"]:
        if case["id"] == "duo-auth":
            # Archived later than this trial and checked in the larger-client study.
            continue
        for p in case["projects"]:
            # The original export trial predates six additional recovery projects.
            # Their exact inputs and outcomes are checked by the control trials.
            if case["id"] in (
                "cairo-lang-casm",
                "ghapi",
                "rasi-mio",
                "pavex_session_memory_store",
            ) and p["name"] not in ("before", "after"):
                continue
            lock = "[[package]]".join(library["blocks"][i] for i in p["lock"]).encode()
            key = (case["compiler"], case["client"] + "-" + case["version"], p["name"], sha(lock))
            require(key not in expected, "duplicate export identity")
            expected[key] = p["diagnostic"]
    for path in controls.glob("exported-*/results.json"):
        inputs = read(path)
        require(
            inputs["image"] == registry.IMAGE and f"host: {HOST}" in inputs["compiler"],
            "export toolchain",
        )
        version = inputs["compiler"].split()[1]
        for trial in inputs["records"]:
            key = (version, trial["client"], trial["project"], trial["lock"])
            require(
                key in expected
                and expected.pop(key) == trial["diagnostic"]
                and trial["exit"] == (101 if trial["diagnostic"] else 0),
                "exported project result drift",
            )
    require(not expected, "unverified built-in reproducer")


def migrations(folder):
    from migrations import PROBES, SPECS

    for name, spec in SPECS.items():
        p = folder / ("migration-" + name)
        d = summary(p)
        runs = d["records"]
        require(
            d["name"] == name
            and [runs[k]["status"] for k in ("before", "after", "successor", "withdraw")]
            == ["pass", "fail", "pass", "fail"]
            and runs["after"] == runs["withdraw"],
            "incorrect successor control",
        )
        require(
            packages(p / "successor/Cargo.lock")[name, spec["version"]] == spec["checksum"],
            "different published successor",
        )
        require(
            runs["broken"] == runs["reverted"]
            and {build.digest(p / key / "Cargo.lock") for key in ("broken", "adapted", "reverted")}
            == {runs["broken"]["lock"]},
            "changed probe dependencies",
        )
        for key, record in runs.items():
            require(build.digest(p / key / "Cargo.lock") == record["lock"], "probe lock drift")
        for key, side, body in PROBES:
            probe = runs[key]
            fail = key in ("broken", "reverted")
            require(
                (p / key / "src/lib.rs").read_text() == spec[body]
                and probe["exit"] == (101 if fail else 0)
                and [e[0] for e in probe["errors"]] == ([spec["code"]] if fail else [])
                and packages(p / key / "Cargo.lock").items()
                <= packages(p / side / "Cargo.lock").items(),
                "incorrect migration probe",
            )


def audit(work):
    for name, (file, studies) in ARCHIVES.items():
        require(sha(file.read_bytes()) == DIGESTS[name], "evidence archive digest drift")
        unpack(work / name, source=file, studies=studies)
    require(read(catalog.DATA) == catalog.build(), "changed project catalog")
    exported(work / "controls")
    migrations(work / "migrations")
    return dict(
        first=exploratory(work / "cargo", work / "checks"),
        registry=registry_checks(work / "cargo"),
        additional=survey_checks(work / "history", work / "checks"),
        historical=boundaries(work / "history"),
        alternatives=other_controls(work / "controls"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="materialize checked data into a new directory")
    arguments = parser.parse_args()
    if arguments.out:
        arguments.out.mkdir(parents=True)
        print(json.dumps(audit(arguments.out), indent=2))
    else:
        with tempfile.TemporaryDirectory(prefix="bl-archives-") as directory:
            print(json.dumps(audit(Path(directory)), indent=2))
