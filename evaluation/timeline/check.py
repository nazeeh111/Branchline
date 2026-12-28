#!/usr/bin/env python3
"""Find every build transition in the seven histories, without assuming monotonicity."""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
PANEL = HERE.parent / "holdout"
sys.path.insert(0, str(PANEL))
from dependencies import EVAL, PAIRS, STABLE, check_lock, identity, vendor  # noqa: E402
from replay import require  # noqa: E402
from study import read, save, sha  # noqa: E402
from verify import validate  # noqa: E402

HISTORY = read(HERE / "versions.json")


def make_plan(name, folder):
    endpoints = PAIRS[name]
    versions = HISTORY[name]
    require(
        all(r["package"] == name for r in versions)
        and [versions[i]["sha256"] for i in (0, -1)] == [e["sha256"] for e in endpoints],
        "wrong chronological interval",
    )
    keys = [tuple(map(int, r["version"].split("."))) for r in versions]
    require(keys == sorted(set(keys)), "release ordering")
    base = PANEL / "results" / name
    previous = read(base / "discovery/plan.json")
    probes = []
    consumers = []
    for w in read(base / "receipt.json")["findings"]:
        (before,) = [p for p in previous["probes"] if p["id"] == w["client"]]
        body = before["body"]
        require(body.count("value.clone()") == 1 and w["code"] == "E0308", "unexpected original")
        client = w["client"]
        direct = client + "-borrow"
        probes.extend(
            [
                dict(id=client, when="!borrow", body=body),
                dict(id=direct, when="borrow", body=body.replace("value.clone()", "value")),
            ]
        )
        consumers.append(dict(id=client, probes=[client, direct], support="true"))
    return dict(
        schema=1,
        package=name,
        features=["borrow"],
        support="true",
        targets=["host"],
        default_features=True,
        forward={},
        probes=probes,
        consumers=consumers,
        revisions=[
            dict(id="v" + r["version"], path=os.path.relpath(EVAL / "corpus" / identity(r), folder))
            for r in versions
        ],
    )


def lint_baseline(name, env, root):
    """Check whether default rustc flags warn about the old reference clone."""
    base = PANEL / "results" / name
    result = {}
    for w in read(base / "receipt.json")["findings"]:
        client = base / "check" / w["path"] / "before"
        proc = subprocess.run(
            [
                "cargo",
                "check",
                "--lib",
                "--offline",
                "--locked",
                "--message-format=json",
                "--target-dir",
                root / "warn" / w["client"],
            ],
            cwd=client,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )
        require(
            proc.returncode == 0, f"original baseline build failed in {name}: {proc.stderr[-900:]}"
        )
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        require(
            any(
                e["reason"] == "compiler-artifact"
                and Path(e["manifest_path"]).resolve() == client / "Cargo.toml"
                for e in events
            ),
            "missing original artifact",
        )
        codes = [
            e["message"]["code"]["code"]
            for e in events
            if e["reason"] == "compiler-message"
            and Path(e["manifest_path"]).resolve() == client / "Cargo.toml"
            and e["message"]["level"] == "warning"
            and e["message"].get("code")
        ]
        result[w["client"]] = sorted(codes)
    return result


def inspect(name, folder, execute=False):
    versions = HISTORY[name]
    plan = make_plan(name, folder)
    require(read(folder / "plan.json") == plan, "different historical plan")
    lock = HERE / "locks" / (name + ".lock")
    check_lock(name, lock.read_text(), HISTORY)
    result = validate(folder / "check", [], execute)
    file = folder / "check/report.json"
    r = read(file)
    n = len(plan["consumers"])
    expected = 2 * n * len(versions)
    require(
        r["version"] == "0.2.0"
        and r["family"]["plan"] == plan
        and r["inputs"]["revisions"]
        == [os.path.relpath(folder / rev["path"], folder / "check") for rev in plan["revisions"]]
        and r["mode"]["audit"]
        and not r["mode"]["online"]
        and r["toolchain"]["rustc"].startswith("rustc " + STABLE + " ")
        and "host: x86_64-unknown-linux-gnu" in r["toolchain"]["rustc"]
        and result["audits"] == expected == r["counts"]["builds"]
        and not r["study"]["disagreements"]
        and not r["study"]["skipped_audits"]
        and r["counts"]["unknown_builds"] == 0,
        "missing or inconsistent builds",
    )
    cells = {
        (a["client"], a["revision"], a["mask"]): a["observed"]
        for a in r["study"]["audit"]
        if a["predicted"] == a["observed"] and a["target"] == 0
    }
    require(len(cells) == expected, "missing independent control")
    warnings = read(folder / "warnings.json")
    require(set(warnings) == {c["id"] for c in plan["consumers"]}, "missing warning check")
    original = read(PANEL / "results" / name / "receipt.json")["findings"]
    clients = []
    failures = 0
    for ci, c in enumerate(plan["consumers"]):
        states = [cells[ci, i, 0] for i in range(len(versions))]
        fixed = [cells[ci, i, 1] for i in range(len(versions))]
        require(
            set(states) == {"pass", "fail"}
            and states[0] == "pass"
            and states[-1] == "fail"
            and set(fixed) == {"pass"},
            "endpoints or reference-preserving edit changed",
        )
        transitions = []
        for i in range(1, len(versions)):
            if states[i] != states[i - 1]:
                transitions.append(
                    dict(
                        before=versions[i - 1]["version"],
                        after=versions[i]["version"],
                        change="regressed" if states[i] == "fail" else "repaired",
                    )
                )
        failures += states.count("fail")
        clients.append(
            dict(
                client=c["id"],
                symbol=original[ci]["origin"]["symbol"],
                states=states,
                transitions=transitions,
                warnings=warnings[c["id"]],
            )
        )
    require(
        all(
            w["diagnostic"]["code"] == "E0308" and w["mask"] == 0
            for item in r["comparisons"]
            for w in item["witnesses"]
        )
        and failures == result["witnesses"] == result["comparisons"].get("regressed", 0),
        "different diagnostic or missing witness",
    )
    return dict(
        crate=name,
        versions=len(versions),
        audits=expected,
        failures=failures,
        edits_checked=expected // 2,
        clients=clients,
        lock=sha(lock),
        report=sha(file),
    )


def measure(binary, name, folder, cache):
    folder.mkdir(parents=True, exist_ok=False)
    save(folder / "plan.json", make_plan(name, folder))
    with tempfile.TemporaryDirectory(prefix="bl-timeline-") as tmp:
        root = Path(tmp).resolve()
        env = vendor(name, root, cache, HISTORY, HERE / "locks")
        env["RUSTUP_TOOLCHAIN"] = STABLE
        save(folder / "warnings.json", lint_baseline(name, env, root))
        proc = subprocess.run(
            [
                binary,
                "check",
                folder / "plan.json",
                "--audit",
                "--max-witnesses",
                "512",
                "--max-checks",
                "5000",
                "--out",
                folder / "check",
            ],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        require(proc.returncode == 1, "unexpected timeline exit status")
        with patch.dict(os.environ, env):
            row = inspect(name, folder, True)
        save(folder / "receipt.json", row)


def publish(name, folder):
    keys = ("plan.json", "warnings.json", "check/report.json", "receipt.json")
    raw = json.dumps(
        {key: (folder / key).read_text() for key in keys}, separators=(",", ":")
    ).encode()
    require(
        all(
            marker not in raw
            for marker in [b"ghp_", b"github_pat_", b"BEGIN PRIVATE KEY", b"/Users/"]
        ),
        "unexpected path",
    )
    text = base64.b64encode(zlib.compress(raw, 9)).decode()
    for n in range(0, len(text), 2400):
        print("HISTORY_DATA", name, n // 2400, text[n : n + 2400])
    print("HISTORY_SHA", name, hashlib.sha256(raw).hexdigest(), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--case", choices=list(HISTORY))
    p.add_argument("--emit", action="store_true")
    args = p.parse_args()
    root = args.out.resolve()
    for name in [args.case] if args.case else HISTORY:
        folder = root / name
        if args.binary:
            measure(args.binary.resolve(), name, folder, args.cache)
        row = inspect(name, folder)
        require(row == read(folder / "receipt.json"), "inconsistent receipt")
        print(
            "TIMELINE",
            name,
            row["audits"],
            row["failures"],
            [(c["symbol"], c["transitions"], c["warnings"]) for c in row["clients"]],
            flush=True,
        )
        if args.emit:
            publish(name, folder)
