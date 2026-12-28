#!/usr/bin/env python3
"""Test old and disjoint new release pairs under additional trait inference constraints."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
PANEL = ROOT.parent / "holdout"
sys.path.insert(0, str(PANEL))
from dependencies import NIGHTLY, PAIRS, STABLE, lockfiles, vendor  # noqa: E402
from replay import require  # noqa: E402
from study import TOOL, api_control, publish_text, read, save, seed, sha  # noqa: E402
from verify import validate  # noqa: E402

NEW = read(ROOT / "pairs.lock.json")
CASES = [n for group in (PAIRS, NEW) for n, v in group.items() if len(v) == 2]
SHARDS = 8
RULES = {
    "infer-equality",
    "infer-parse",
    "infer-order",
    "infer-borrow",
    "infer-borrow-mut",
    "infer-as-mut",
    "infer-extend",
    "infer-collect",
    "infer-index",
    "infer-from",
}


def dataset(name):
    return (NEW, ROOT / "locks") if name in NEW else (PAIRS, PANEL / "locks")


def narrow(plan):
    selected = [p for p in plan["probes"] if p["origin"]["rule"] in RULES]
    selected_ids = {p["id"] for p in selected}
    return dict(
        plan, probes=selected, consumers=[c for c in plan["consumers"] if c["id"] in selected_ids]
    )


def baseline(out, w, env, target):
    root = out / w["path"] / "before"
    cmd = [
        "cargo",
        "check",
        "--locked",
        "--lib",
        "--offline",
        "--message-format=json",
        "--target-dir",
        target,
    ]
    proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=420)
    require(proc.returncode == 0, f"cannot independently rebuild {root}: {proc.stderr[-500:]}")
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    own = [
        e
        for e in events
        if e.get("manifest_path") and Path(e["manifest_path"]).resolve() == root / "Cargo.toml"
    ]
    require(any(e["reason"] == "compiler-artifact" for e in own), "missing baseline artifact")
    return [
        ((m.get("code") or {}).get("code") or "uncoded")
        for e in own
        if e["reason"] == "compiler-message" and (m := e["message"])["level"] == "warning"
    ]


def record(name, folder, execute=False):
    versions, locks = dataset(name)
    require(read(folder / "seed.json") == seed(name, folder, versions), "different seed")
    where = folder / "discovery"
    info = read(where / "discovery.json")
    require(
        info["inference_probes"]
        and not info["speculative_shadow_probes"]
        and len(info["contexts"]) == 1
        and info["contexts"][0]["guard"] == "true"
        and not info["contexts"][0]["features"]
        and not info["unvisited_assignments"],
        "wrong discovery policy",
    )
    result = dict(
        crate=name,
        versions=[e["version"] for e in versions[name]],
        sample="additional" if name in NEW else "earlier",
        locks={p.name: sha(p) for p, _ in lockfiles(name, versions, locks)},
        discovery_probes=info["probes"],
        partial=info["partial"],
        probes=0,
        findings=[],
    )
    if info["probes"]:
        plan = read(where / "plan.json")
        require(
            len(plan["probes"]) == len(plan["consumers"]) == info["probes"]
            and plan["package"] == name
            and plan["revisions"] == seed(name, where, versions)["revisions"]
            and plan["targets"] == ["host"]
            and not plan["features"]
            and plan["default_features"],
            "bad release identities or proposed bodies",
        )
        inputs = narrow(plan)
        result["probes"] = len(inputs["probes"])
        require(read(where / "inference.json") == inputs, "different inference hypotheses")
    if result["probes"] == 0:
        require(not (folder / "check").exists(), "unexpected check")
        return dict(result, status="unresolved" if info["partial"] else "untested")
    out = folder / "check"
    counts = validate(out, [], execute, edits=execute)
    r = read(out / "report.json")
    require(
        r["family"]["plan"] == inputs
        and r["mode"]["audit"]
        and r["mode"]["attribute"]
        and not r["mode"]["online"]
        and not r["study"]["disagreements"]
        and r["toolchain"]["rustc"].startswith("rustc " + STABLE + " ")
        and r["toolchain"]["cargo"].startswith("cargo " + STABLE + " ")
        and "host: x86_64-unknown-linux-gnu" in r["toolchain"]["rustc"]
        and len(r["comparisons"]) == result["probes"]
        and r["counts"]["builds"] == 2 * result["probes"]
        and r["inputs"]["revisions"]
        == [rev["path"] for rev in seed(name, out, versions)["revisions"]],
        "invalid check",
    )
    result.update(
        status="checked",
        audits=counts["audits"],
        skipped=r["study"]["skipped_audits"],
        comparisons=counts["comparisons"],
        report=sha(out / "report.json"),
    )
    audits = {(a["client"], a["revision"]): a for a in r["study"]["audit"]}
    for i, (c, p) in enumerate(zip(r["comparisons"], inputs["probes"], strict=True)):
        require(
            c["client"] == p["id"]
            and inputs["consumers"][i] == dict(id=p["id"], support="true", probes=[p["id"]]),
            "different active probe",
        )
        for w in c["witnesses"]:
            require(
                c["regressed"]["count"] == 1
                and all(
                    audits[(i, side)]["predicted"] == audits[(i, side)]["observed"] == status
                    for side, status in enumerate(("pass", "fail"))
                ),
                "incomplete witness audit",
            )
            before = out / w["path"] / "before/src/lib.rs"
            after = out / w["path"] / "after/src/lib.rs"
            require(before.read_bytes() == after.read_bytes(), "programmable difference in clients")
            result["findings"].append(
                dict(
                    probe=p["id"],
                    origin=p["origin"],
                    witness=w["path"],
                    source=sha(before),
                    diagnostic=w["diagnostic"]["code"],
                    minimal=w["statement_minimal"],
                    causes=[
                        dict(file=a["file"], line=a["first"], edit=a["edit"])
                        for a in w["causes"]
                        if a["verified"]
                    ],
                )
            )
    require(
        counts["witnesses"] == len(result["findings"]) == counts["comparisons"].get("regressed", 0),
        "witness mismatch",
    )
    if result["findings"] and not execute:
        result["api"] = read(folder / "api.json")
        warnings = read(folder / "warnings.json")
        require(
            result["api"]["tool"] == TOOL
            and result["api"]["exit"] in (0, 100)
            and any("checks:" in s for s in result["api"]["summary"])
            and set(warnings) == {w["probe"] for w in result["findings"]},
            "incomplete controls",
        )
        for w in result["findings"]:
            w["baseline_warnings"] = warnings[w["probe"]]
    return result


def run(binary, name, folder, cache):
    folder.mkdir(parents=True, exist_ok=False)
    releases, locks = dataset(name)
    save(folder / "seed.json", seed(name, folder, releases))
    with tempfile.TemporaryDirectory(prefix="bl-infer-") as scratch:
        base = Path(scratch).resolve()
        env = vendor(name, base, cache, releases, locks)
        nightly = dict(env, RUSTUP_TOOLCHAIN=NIGHTLY)
        stable = dict(env, RUSTUP_TOOLCHAIN=STABLE)
        where = folder / "discovery"
        proc = subprocess.run(
            [binary, "discover", folder / "seed.json", "--out", where, "--inference"], env=nightly
        )
        info = read(where / "discovery.json")
        require(
            proc.returncode == (3 if info["partial"] or not info["probes"] else 0),
            "wrong discovery exit",
        )
        if info["probes"]:
            selected = narrow(read(where / "plan.json"))
            save(where / "inference.json", selected)
            if selected["probes"]:
                cmd = [
                    binary,
                    "check",
                    where / "inference.json",
                    "--out",
                    folder / "check",
                    "--attribute",
                    "--audit",
                ]
                result = subprocess.run(cmd, env=stable, capture_output=True, text=True)
                require(
                    result.returncode in (0, 1, 3)
                    and result.returncode == read(folder / "check/report.json")["exit"],
                    f"could not check {name}: {result.stderr[-600:]}",
                )
        with patch.dict(os.environ, stable):
            row = record(name, folder, True)
        if row["findings"]:
            audit = {
                w["probe"]: baseline(
                    folder / "check",
                    dict(path=w["witness"]),
                    stable,
                    base / "baselines" / w["probe"],
                )
                for w in row["findings"]
            }
            save(folder / "warnings.json", audit)
            save(folder / "api.json", api_control(name, nightly, base, releases))
    row = record(name, folder)
    save(folder / "receipt.json", row)
    print(
        "INFERENCE",
        name,
        row["status"],
        row["probes"],
        len(row["findings"]),
        [
            (
                w["origin"]["symbol"],
                w["origin"]["rule"],
                w["diagnostic"],
                w["baseline_warnings"],
                len(w["causes"]),
            )
            for w in row["findings"]
        ],
        row.get("api", {}).get("exit"),
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--emit", action="store_true")
    choice = p.add_mutually_exclusive_group()
    choice.add_argument("--case", choices=CASES, action="append")
    choice.add_argument("--shard", type=int, choices=range(SHARDS))
    args = p.parse_args()
    require(len(CASES) == len(set(CASES)) == 138, "expected all selected cases")
    names = args.case or (CASES if args.shard is None else CASES[args.shard :: SHARDS])
    failures = []
    for name in names:
        try:
            folder = args.root.resolve() / name
            if args.binary:
                run(args.binary.resolve(), name, folder, args.cache)
            require(record(name, folder) == read(folder / "receipt.json"), "receipt mismatch")
            if args.emit:
                publish_text(name, folder)
        except Exception as exc:
            print("RECHECK", name, type(exc).__name__, str(exc)[:640], file=sys.stderr, flush=True)
            failures.append(name)
    require(not failures, f"incomplete comparisons {failures}")
    print("Validated", len(names), "release pairs")
