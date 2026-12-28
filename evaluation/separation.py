#!/usr/bin/env python3
"""Check test selection with an independent oracle, exhaustive small covers and stock Cargo."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from itertools import combinations
from pathlib import Path

from revisions import FEATURES, expectation, family, inputs
from verify import expression, require, validate

HERE = Path(__file__).resolve().parent


def dump(path, value):
    with path.open("x") as f:
        print(json.dumps(value, sort_keys=True, indent=2), file=f)


def read(path):
    return json.loads(path.read_text())


def run_suite(binary, report, limit=None):
    cmd = [binary, "suite", report, "--json"]
    if limit is not None:
        cmd.extend(["--max-search", str(limit)])
    return json.loads(subprocess.check_output(cmd))


def columns():
    """The hand-written mutation model is independent of every Branchline verdict."""
    plan = family()
    expected = expectation()
    table = {}
    for consumer in plan["consumers"]:
        for mask in range(32):
            bits = tuple(bool((1 << i) & mask) for i in range(5))
            selected = [f for i, f in enumerate(FEATURES) if bits[i]]
            if not expression(consumer["support"], selected):
                continue
            key = consumer["id"], bits
            table[consumer["id"], mask] = [
                "fail" if key in expected.get(r["id"], set()) else "pass" for r in plan["revisions"]
            ]
    require(len(table) == 32, "wrong modeled support")
    return table


def separate(values):
    return {
        (i, j)
        for i, j in combinations(range(len(values)), 2)
        if {values[i], values[j]} == {"pass", "fail"}
    }


def check_answer(answer, table):
    names = [r["id"] for r in family()["revisions"]]
    require(
        answer["schema"] == "branchline-suite/1"
        and answer["revisions"] == names
        and answer["supported_per_revision"] == len(table)
        and answer["minimum_proven"]
        and answer["lower_bound"] == len(answer["tests"]) == 4,
        "invalid minimum selection",
    )
    cols = [separate(r) for r in table.values()]
    all_pairs = set().union(*cols)
    checked = 0
    for k in range(len(answer["tests"])):
        for trial in combinations(cols, k):
            checked += 1
            require(set().union(*trial) != all_pairs, "a smaller suite exists")
    require(checked == 5489, "did not exhaust all smaller subsets")
    chosen = []
    for case in answer["tests"]:
        mask = case["mask"]
        values = table[case["client"], mask]
        different = separate(values)
        require(
            case["target"] == "host"
            and case["features"] == [f for i, f in enumerate(FEATURES) if mask & (1 << i)]
            and case["outcomes"] == values
            and case["distinguishes"] == len(different),
            "selected an unsupported test or changed an outcome",
        )
        chosen.append(different)
    require(
        set().union(*chosen) == all_pairs
        and len(all_pairs) == 135
        and answer["same_outcomes"] == [["published", "p00"]]
        and not answer["unresolved_pairs"],
        "selection lost a distinction",
    )
    seen = set()
    for pair in answer["distinguished"]:
        key = names.index(pair["left"]), names.index(pair["right"])
        which = pair["test"]
        require(
            type(which) is int
            and 0 <= which < len(chosen)
            and key in chosen[which]
            and key not in seen,
            "false or repeated claim of a distinguishing test",
        )
        seen.add(key)
    require(seen == all_pairs, "missing pair")
    return checked


def ordinary(root, answer):
    """Separate renderer and one fresh, ordinary Cargo target per selected build."""
    plan = family()
    rows = []
    by_id = {p["id"]: p for p in plan["probes"]}
    for idx, case in enumerate(answer["tests"]):
        client = next(c for c in plan["consumers"] if c["id"] == case["client"])
        active = [
            by_id[name]
            for name in client["probes"]
            if expression(by_id[name].get("when", "true"), case["features"])
        ]
        body = "\n".join(
            "pub fn probe_" + str(k) + "() {\n" + p["body"] + "\n}\n" for k, p in enumerate(active)
        )
        forwarded = ["compact"] if "compact" in case["features"] else []
        for ri, revision in enumerate(plan["revisions"]):
            package = (root / revision["path"]).resolve()
            with tempfile.TemporaryDirectory(prefix="bl-column-") as tmp:
                dest = Path(tmp)
                (dest / "src").mkdir()
                manifest = '[workspace]\n[package]\nname="independent_client"\nversion="1.0.0"\nedition="2021"\n[dependencies]\n'
                manifest += (
                    'api = { package="series", path='
                    + json.dumps(str(package))
                    + ", features="
                    + json.dumps(forwarded)
                    + " }\n"
                )
                (dest / "Cargo.toml").write_text(manifest)
                (dest / "src/lib.rs").write_text(body)
                env = dict(
                    os.environ,
                    CARGO_TARGET_DIR=str(dest / "target"),
                    CARGO_NET_OFFLINE="true",
                    CARGO_INCREMENTAL="0",
                    CARGO_ENCODED_RUSTFLAGS="",
                    RUSTC_WRAPPER="",
                    RUSTC_WORKSPACE_WRAPPER="",
                )
                for item in (
                    "BRANCHLINE_COMPILER_REQUEST",
                    "CARGO_BUILD_TARGET",
                    "RUSTFLAGS",
                    "CARGO_BUILD_BUILD_DIR",
                ):
                    env.pop(item, None)
                proc = subprocess.run(
                    ["cargo", "check", "--offline", "--lib", "--message-format=json"],
                    cwd=dest,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
                messages = [
                    json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")
                ]
                success = case["outcomes"][ri] == "pass"
                api = [
                    m
                    for m in messages
                    if m["reason"] == "compiler-artifact"
                    and Path(m["manifest_path"]).resolve() == package / "Cargo.toml"
                ]
                diagnostics = [
                    m
                    for m in messages
                    if m["reason"] == "compiler-message" and m["message"]["level"] == "error"
                ]
                codes = sorted(
                    {m["message"]["code"]["code"] for m in diagnostics if m["message"]["code"]}
                )
                require(
                    len(api) == 1
                    and api[0]["features"] == forwarded
                    and not api[0]["fresh"]
                    and proc.returncode == (0 if success else 101)
                    and [m["success"] for m in messages if m["reason"] == "build-finished"]
                    == [success]
                    and all(m["target"]["name"] == "independent_client" for m in diagnostics)
                    and ((not diagnostics) if success else bool(codes))
                    and "internal compiler error" not in proc.stderr,
                    f"missing or different stock build {case['client']} {forwarded} {revision['id']}: {proc.stderr[-240:]}",
                )
                rows.append(
                    dict(
                        test=idx,
                        version=revision["id"],
                        verdict="pass" if success else "fail",
                        codes=codes,
                        source=hashlib.sha256(body.encode()).hexdigest(),
                        features=forwarded,
                    )
                )
    return rows


def check_plans(binary, root, report, result):
    with tempfile.TemporaryDirectory(prefix="bl-selected-plans-") as tmp:
        out = Path(tmp) / "subset with spaces"
        request = [binary, "suite", report, "--plans", out, "--json"]
        require(
            json.loads(subprocess.check_output(request)) == read(out / "suite.json") == result,
            "export disagrees with the selected tests",
        )
        require(
            subprocess.run(request, capture_output=True).returncode == 2
            and read(out / "suite.json") == result,
            "selection overwrote earlier results",
        )
        for i, test in enumerate(result["tests"]):
            path = out / f"case-{i:04}.json"
            plan = read(path)
            expected = family()
            require(
                len(plan["consumers"]) == 1
                and plan["consumers"][0]["id"] == test["client"]
                and plan["targets"] == [test["target"]]
                and plan["features"] == FEATURES
                and plan["probes"]
                == [dict(p, when=p.get("when", "true")) for p in expected["probes"]]
                and all(
                    (path.parent / a["path"]).resolve() == (root / b["path"]).resolve()
                    and a["id"] == b["id"]
                    for a, b in zip(plan["revisions"], expected["revisions"], strict=True)
                ),
                "selected input paths or bodies changed",
            )
            valid = [
                mask
                for mask in range(32)
                if expression(
                    plan["support"], [name for k, name in enumerate(FEATURES) if mask & (1 << k)]
                )
            ]
            require(valid == [test["mask"]], "new plan is not a single assignment")
            dest = out / f"checked-{i}"
            proc = subprocess.run(
                [binary, "check", path, "--direct", "--out", dest], capture_output=True
            )
            require(proc.returncode == 1, "selected check failed to reproduce a break")
            validate(dest, [], False)
            runs = [r for r in read(dest / "report.json")["runs"] if r["role"] == "direct"]
            require(
                len(runs) == len(result["revisions"])
                and {r["revision"]: r["status"] for r in runs}
                == dict(zip(result["revisions"], test["outcomes"], strict=True))
                and all(r["local"] == test["features"] for r in runs),
                "direct plan replay drifted",
            )


def controls(binary):
    pulse = run_suite(binary, HERE / "results/dependencies")
    require(
        pulse["tests"][0]["features"] == ["compact", "metrics"]
        and len(pulse["distinguished"]) == 2
        and pulse["same_outcomes"] == [["published", "preserve"]],
        "Pulse selection changed",
    )
    wide = run_suite(binary, HERE / "results/wide/complete")
    require(
        wide["supported_per_revision"] == 1 << 48
        and len(wide["tests"]) == 1
        and wide["tests"][0]["features"] == ["std", "text"],
        "wrong wide representative",
    )
    incomplete = run_suite(binary, HERE / "results/wide/exhausted")
    require(
        not incomplete["tests"]
        and len(incomplete["unresolved_pairs"]) == 1
        and not incomplete["same_outcomes"],
        "unknown credited as equality",
    )
    history = run_suite(binary, HERE / "intervals/results/serde_bytes/check")
    require(
        len(history["unresolved_pairs"]) == 15
        and all("v0.11.18" in pair for pair in history["unresolved_pairs"])
        and len(history["same_outcomes"]) == 61
        and len(history["distinguished"]) == 44,
        "an unavailable release concealed or invented a difference",
    )
    with tempfile.TemporaryDirectory(prefix="bl-suite-reject-") as tmp:
        path = Path(tmp) / "report.json"
        for k in ("disagreements", "skipped_audits"):
            doc = read(HERE / "results/dependencies/report.json")
            doc["study"][k] = 1
            path.write_text(json.dumps(doc))
            require(
                subprocess.run([binary, "suite", path], capture_output=True).returncode == 2,
                "accepted invalid audits",
            )
    print(
        "Verified Pulse, the 48-variable complete and exhausted reports, and the blocked release."
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("binary", type=Path)
    p.add_argument(
        "--recheck-plans",
        action="store_true",
        help="export each chosen case and check its narrowed support with --direct",
    )
    p.add_argument(
        "--study", type=Path, help="generated 16-proposal input containing cases and plan.json"
    )
    p.add_argument("--report", type=Path, help="the full audited Branchline output for this input")
    p.add_argument(
        "--save", type=Path, help="save the answer and ordinary build outcomes to a new directory"
    )
    args = p.parse_args()
    binary = args.binary.resolve()
    controls(binary)
    if not args.study:
        require(not args.report and not args.save, "missing study")
        return
    inputs(args.study, False)
    require(args.report is not None, "missing audited report")
    summary = validate(args.report, [], False)
    report = read(args.report / "report.json")
    require(
        summary["audits"] == 544
        and summary["comparisons"] == dict(regressed=246, retained=266)
        and [v["id"] for v in report["family"]["plan"]["revisions"]]
        == [v["id"] for v in family()["revisions"]],
        "missing reference outcomes",
    )
    table = columns()
    selection = run_suite(binary, args.report)
    checked = check_answer(selection, table)
    if args.recheck_plans:
        check_plans(binary, args.study, args.report, selection)
    rows = ordinary(args.study, selection)
    require(len(rows) == 68, "missing independent checks")
    result = dict(
        checks=len(rows),
        failed=sum(r["verdict"] == "fail" for r in rows),
        smaller_subsets=checked,
        selected=len(selection["tests"]),
        pairs=len(selection["distinguished"]),
        tests=selection["tests"],
    )
    if args.save:
        args.save.mkdir(exist_ok=False, parents=True)
        for name, obj in [("suite", selection), ("checks", rows), ("summary", result)]:
            dump(args.save / (name + ".json"), obj)
    print("::notice title=Separation::" + json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("::error title=Suite check::" + str(e)[:700].replace("\n", " "))
        raise
