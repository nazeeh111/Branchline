#!/usr/bin/env python3
"""Repeat the fixed release suite and an explicit width sweep with three controls.

A report is accepted only after two independent checkers agree and every
assignment has a matching verdict and upstream feature set from every arm.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from statistics import median

from certificate import validate as certificate
from suite import HERE, PACKAGES
from verify import require, validate


def read(path):
    return json.loads(path.read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


SPEC = read(HERE / "scaling.json")
ARMS = SPEC["order"]
CONTROLS = ARMS[:-1]
COMPATIBLE = list(SPEC["extensions"])


def extend(case, width, dest):
    source = HERE / "plans" / (case + ".json")
    plan = read(source)
    for flag, body in SPEC["extensions"][case]:
        plan["features"].append(flag)
        plan["probes"].append(dict(id=flag, when=flag, body=body))
    require(
        len(set(plan["features"])) == len(plan["features"]) == max(SPEC["widths"]),
        "incorrect flag inventory",
    )
    names = plan["features"][:width]
    plan["features"] = names
    plan["probes"] = [p for p in plan["probes"] if p.get("when") in [None, *names]]
    active = [p["when"] for p in plan["probes"] if "when" in p]
    require(
        sorted(list(plan.get("forward", {}).values()) + active) == sorted(names)
        and len(set(p["body"] for p in plan["probes"])) == len(plan["probes"]),
        "feature with missing or duplicate obligation",
    )
    for revision in plan["revisions"]:
        revision["path"] = os.path.relpath(source.parent / revision["path"], dest.parent)
    return json.dumps(plan, indent=2) + "\n"


def plans(root, generate, quick):
    p = root / "plans"
    if generate:
        p.mkdir()
    result = {}
    if not quick:
        for case in PACKAGES:
            result["fixed-" + case] = HERE / "plans" / (case + ".json")
    for width in SPEC["widths"][:1] if quick else SPEC["widths"]:
        for case in COMPATIBLE:
            name = f"{case}-{width}"
            path = p / (name + ".json")
            content = extend(case, width, path)
            if generate:
                path.write_text(content)
            require(path.read_text() == content, "changed sweep input")
            result[name] = path
    return result


def rotate(values, n):
    k = n % len(values)
    return values[k:] + values[:k]


def execute(binary, plan, path, order):
    for arm in order:
        dest = path / arm
        if arm == "branchline":
            cmd = [HERE / "measure.py", binary, plan, dest, "--no-incremental"]
        else:
            save = dest.with_suffix(".json")
            if arm == "rustc":
                cmd = [HERE / "rustc_control.py", plan, save]
            elif arm == "workspace":
                cmd = [HERE / "workspace.py", plan, save, "--jobs", "2", "--no-incremental"]
            else:
                require(arm == "hack", "unexpected arm")
                cmd = [HERE / "oracle.py", plan, save, "--mode", "hack", "--no-incremental"]
        print(path.name, arm, flush=True)
        subprocess.run([sys.executable, *cmd], check=True)


def verify_case(plan, path, replay):
    root = path / "branchline"
    timing = read(root / "timing.json")
    report = read(root / "report.json")
    require(
        timing["plan_sha256"] == digest(plan)
        and timing["report_sha256"] == digest(root / "report.json")
        and not timing["incremental"]
        and not report["mode"]["cargo_incremental"],
        "changed input, report or incremental mode",
    )
    controls = [path / (name + ".json") for name in CONTROLS]
    evidence = validate(root, controls, replay, arms=CONTROLS)
    require(
        all(c["same_incremental"] for c in evidence["controls"]), "different incremental settings"
    )
    symbolic = certificate(root, plan)
    builds = sum(evidence["builds"].values())
    require(
        builds == symbolic["counts"]["builds"] == 2 << len(read(plan)["features"]),
        "non-exhaustive workload",
    )
    cpu = dict(branchline=timing["cpu_seconds"])
    wall = dict(branchline=timing["wall_seconds"])
    for key, c in zip(CONTROLS, controls, strict=True):
        data = read(c)
        cpu[key] = data["cpu_seconds"]
        wall[key] = data["wall_seconds"]
        require(data["mode"] == key, "incorrect control file")
    require(all(0 < v < 1_000_000 for v in (*cpu.values(), *wall.values())), "invalid duration")
    return dict(
        cpu=cpu,
        wall=wall,
        builds=builds,
        comparisons=evidence["comparisons"],
        inputs=timing["plan_sha256"],
        binary=timing["binary_sha256"],
        report=timing["report_sha256"],
        controls={k: digest(c) for k, c in zip(CONTROLS, controls, strict=True)},
        host=timing["host"],
        rustc=report["toolchain"]["rustc"].splitlines()[0],
        cargo=report["toolchain"]["cargo"].splitlines()[0],
        cargo_checks=report["counts"]["cargo_checks"],
        refinements=report["counts"]["rustc_refinements"],
    )


def aggregate(rows, trials):
    require({r["trial"] for r in rows} == set(range(1, trials + 1)), "missing trials")
    grouped = [[r for r in rows if r["trial"] == i] for i in range(1, trials + 1)]
    counts = [
        (sum(r["builds"] for r in group), sum(r["comparisons"].get("regressed", 0) for r in group))
        for group in grouped
    ]
    require(len(set(counts)) == 1, "totals changed across repetitions")
    builds, broken = counts[0]
    costs = {name: [sum(r["cpu"][name] for r in group) for group in grouped] for name in ARMS}
    ratios = {
        name: [x / y for x, y in zip(costs[name], costs["branchline"], strict=True)]
        for name in CONTROLS
    }
    return dict(
        builds=builds,
        regressed=broken,
        cpu_seconds={a: median(v) for a, v in costs.items()},
        per_cpu_hour={a: builds * 3600 / median(v) for a, v in costs.items()},
        speedup={
            a: dict(median=median(v), minimum=min(v), maximum=max(v)) for a, v in ratios.items()
        },
    )


def summarize(rows, trials, cases):
    require(
        len({(r["binary"], r["rustc"], r["cargo"], r["host"]) for r in rows}) == 1,
        "compiler, host or binary changed",
    )
    require(
        len(rows) == len(cases) * trials
        and {(r["case"], r["trial"]) for r in rows}
        == {(c, t) for c in cases for t in range(1, trials + 1)},
        "missing or duplicated measurements",
    )
    groups = {}
    for name in cases:
        chosen = [r for r in rows if r["case"] == name]
        require(
            len({r["inputs"] for r in chosen}) == 1
            and all(r["comparisons"] == chosen[0]["comparisons"] for r in chosen),
            "workload drift",
        )
        groups[name] = aggregate(chosen, trials)
    if "fixed-arrayvec" in cases:
        for key, names in [("compatible", COMPATIBLE), ("primary", COMPATIBLE + ["itoa"])]:
            selected = [r for r in rows if r["case"] in ["fixed-" + n for n in names]]
            groups[key] = aggregate(selected, trials)
    for w in SPEC["widths"]:
        selected = [r for r in rows if r["case"] in [f"{n}-{w}" for n in COMPATIBLE]]
        if selected:
            groups[f"width-{w}"] = aggregate(selected, trials)
    return groups


def markdown(groups, trials):
    lines = [
        "# Exhaustive configuration throughput",
        "",
        f"Each row uses {trials} paired runs. Rates count both sides. Regression counts use pairs. Times are median child CPU seconds. Ratios are medians of paired rate ratios.",
        "",
        "| Workload | Verdicts | Broken pairs | CPU seconds | Verdicts per CPU-hour | vs cargo-hack | vs workspace | vs rustc |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, data in groups.items():
        ratios = " | ".join(f"{data['speedup'][key]['median']:.2f}×" for key in CONTROLS)
        lines.append(
            f"| {name} | {data['builds']:,} | {data['regressed']:,} | "
            f"{data['cpu_seconds']['branchline']:.3f} | {data['per_cpu_hour']['branchline']:,.0f} | {ratios} |"
        )
    lines += [
        "",
        "The fixed compatible aggregate includes arrayvec, bytes and once_cell-clean. The fixed primary aggregate also includes the itoa major migration. The mixed once_cell case is separate. Each width combines only the three compatible pairs. No width is pooled with another or with the fixed trial.",
        "",
    ]
    return "\n".join(lines)


def process(root, binary, quick):
    if binary:
        root.mkdir(parents=True, exist_ok=False)
    catalog = plans(root, bool(binary), quick)
    trials = 1 if quick else SPEC["trials"]
    results = []
    for trial in range(1, trials + 1):
        for index, name in enumerate(rotate(list(catalog), (trial - 1) * 5)):
            path = root / f"{name}-trial-{trial}"
            order = rotate(ARMS, list(catalog).index(name) + trial - 1)
            if binary:
                path.mkdir()
                execute(binary, catalog[name], path, order)
            r = verify_case(catalog[name], path, bool(binary))
            row = dict(case=name, trial=trial, order=order, **r)
            print("EXHAUSTIVE_ROW", json.dumps(row, separators=(",", ":")), flush=True)
            results.append(row)
    info = dict(
        trials=trials,
        profile="smoke" if quick else "full",
        spec=digest(HERE / "scaling.json"),
        rows=results,
        groups=summarize(results, trials, list(catalog)),
    )
    note = markdown(info["groups"], trials)
    if binary:
        (root / "summary.json").write_text(json.dumps(info, indent=2) + "\n")
        (root / "RESULTS.md").write_text(note)
    else:
        require(
            read(root / "summary.json") == info and (root / "RESULTS.md").read_text() == note,
            "archived aggregate drift",
        )
    print(note)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument(
        "--binary", type=Path, help="create new results, otherwise recheck saved raw inputs"
    )
    p.add_argument(
        "--smoke", action="store_true", help="only the three width-4 cases, one repetition"
    )
    args = p.parse_args()
    process(args.out.resolve(), args.binary.resolve() if args.binary else None, args.smoke)
