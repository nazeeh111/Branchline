#!/usr/bin/env python3
"""Locate transitions using the saved clients. Check explicit type choices on every release."""

import argparse
import base64
import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent
sys.path.insert(0, str(EVAL / "holdout"))
import feature_edges  # noqa: E402
from dependencies import NIGHTLY, STABLE, check_lock, identity, vendor  # noqa: E402
from replay import require  # noqa: E402
from study import read, save, sha  # noqa: E402
from verify import validate  # noqa: E402

VERSIONS = read(HERE / "versions.json")


def entries(releases, root):
    return [
        dict(id="v" + row["version"], path=os.path.relpath(EVAL / "corpus" / identity(row), root))
        for row in releases
    ]


def initial(name, folder):
    releases = VERSIONS[name]
    return dict(schema=1, package=name, revisions=entries([releases[0], releases[-1]], folder))


def comparison(name, folder):
    # Check the same programs as the preceding trial, then add one separate
    # read-through-a-map example for the newly uncovered borrowing change.
    previous = EVAL / "inference/results" / name
    docs = folder / "discovery"
    require(read(folder / "seed.json") == initial(name, folder), "seed drift")
    info = read(docs / "discovery.json")
    require(
        info["inference_probes"]
        and info["control_feature"] == "explicit_types"
        and not info["partial"]
        and not info["speculative_shadow_probes"],
        "incomplete control generation",
    )
    controls = read(docs / "controls.json")
    data = read(previous / "receipt.json")
    old = read(previous / "discovery/inference.json")
    require(
        controls["revisions"] == initial(name, docs)["revisions"]
        and controls["features"] == ["explicit_types"]
        and controls["default_features"]
        and controls["package"] == name
        and controls["support"] == "true"
        and not controls["forward"]
        and controls["targets"] == ["host"],
        "changed configuration policy",
    )
    wanted = {w["probe"] for w in data["findings"]}
    originals = {
        (p["origin"]["rule"], p["origin"]["symbol"], p["body"])
        for p in old["probes"]
        if p["id"] in wanted
    }
    probes = {p["id"]: p for p in controls["probes"]}
    selected = []
    for c in controls["consumers"]:
        a, b = [probes[x] for x in c["probes"]]
        key = (a["origin"]["rule"], a["origin"]["symbol"], a["body"])
        if key in originals:
            originals.remove(key)
        elif name != "tinystr" or key[:2] != ("infer-lookup", "api::TinyAsciiStr"):
            continue
        require(
            c["id"] == a["id"]
            and c["support"] == "true"
            and a["when"] == "!explicit_types"
            and b["when"] == "explicit_types"
            and a["body"] != b["body"],
            "unpaired rewrite",
        )
        selected.append(c)
    require(
        not originals and len(selected) == len(wanted) + int(name == "tinystr"),
        "lost original or lookup client",
    )
    return dict(
        controls,
        revisions=entries(VERSIONS[name], folder),
        consumers=selected,
        probes=[probes[i] for c in selected for i in c["probes"]],
    )


def validate_history(folder, plan):
    verification = validate(folder / "check", [], False)
    d = read(folder / "check/report.json")
    history = read(folder / "history.json")
    # 0.11.18 fails inside serde_bytes before either expression is checked.
    # Keep this gap in both columns and require exactly its original evidence.
    blocked = ["v0.11.18"] if plan["package"] == "serde_bytes" else []
    unknown = [r for r in d["runs"] if r["status"] == "unknown"]
    require(
        sorted(r["revision"] for r in unknown) == blocked * 3
        and all("visit_byte_buf" in r["detail"] and "Visitor" in r["detail"] for r in unknown),
        "unexpected blocked revision",
    )
    order = [r["id"] for r in plan["revisions"]]
    total = 2 * len(plan["consumers"]) * len(order)
    require(
        d["family"]["plan"] == plan
        and d["mode"]["audit"]
        and not d["mode"]["online"]
        and d["toolchain"]["rustc"].startswith("rustc " + STABLE + " ")
        and "host: x86_64-unknown-linux-gnu" in d["toolchain"]["rustc"]
        and verification["audits"] == total == d["counts"]["builds"]
        and not d["study"]["disagreements"]
        and d["counts"]["unknown_builds"] == 2 * len(blocked)
        and not d["study"]["skipped_audits"],
        "incomplete observations",
    )
    observed = {
        (a["client"], a["revision"], a["mask"]): a["observed"]
        for a in d["study"]["audit"]
        if a["target"] == 0 and a["observed"] == a["predicted"]
    }
    require(
        len(observed) == total
        and history["order"] == order
        and history["features"] == plan["features"]
        and not history["audit_disagreements"]
        and not history["skipped_audits"]
        and history["supported_per_revision"] == len(plan["consumers"]) * 2,
        "wrong timeline inputs",
    )
    clients = []
    for ci, (c, t) in enumerate(zip(plan["consumers"], history["timelines"], strict=True)):
        matrix = [[observed[ci, i, mask] for i in range(len(order))] for mask in range(2)]
        states = matrix[0]
        require(
            states[0] == "pass"
            and states[-1] == "fail"
            and t["client"] == c["id"]
            and t["baseline_passed"]["count"] == 2
            and len(t["steps"]) == len(order) - 1
            and all(
                matrix[1][i] == ("unknown" if v in blocked else "pass")
                and (states[i] == "unknown") == (v in blocked)
                for i, v in enumerate(order)
            ),
            "failed control or changed endpoint",
        )
        # Enumerate both possible completions at a blocked version. Definite
        # events must hold in every completion, possible first failures in any.
        completions = [
            list(itertools.product(*[("pass", "fail") if s == "unknown" else (s,) for s in line]))
            for line in matrix
        ]
        changes = []
        for i, step in enumerate(t["steps"], 1):
            require([step["from"], step["to"]] == order[i - 1 : i + 1], "wrong adjacency")
            expected = {
                k: set()
                for k in ("regressed", "repaired", "unresolved", "first_possible", "first_definite")
            }
            for mask, choices in enumerate(completions):
                transitions = {line[i - 1 : i + 1] for line in choices}
                first = {line[i] == "fail" and "fail" not in line[:i] for line in choices}
                if transitions == {("pass", "fail")}:
                    expected["regressed"].add(mask)
                if transitions == {("fail", "pass")}:
                    expected["repaired"].add(mask)
                if len(transitions) > 1:
                    expected["unresolved"].add(mask)
                if True in first:
                    expected["first_possible"].add(mask)
                if first == {True}:
                    expected["first_definite"].add(mask)
            for k, masks in expected.items():
                region = step[k]
                minimum = None if not masks else ([] if 0 in masks else ["explicit_types"])
                formula = ["false", "!explicit_types", "explicit_types", "true"][
                    sum(1 << m for m in masks)
                ]
                actual = set()
                for mask in range(2):
                    node = region["root"]
                    if node >= 2:
                        entry = history["decision_nodes"][node - 2]
                        require(entry["var"] == 0, "unexpected variable")
                        node = entry["on" if mask else "off"]
                    require(node in (0, 1), "unexpected depth")
                    if node:
                        actual.add(mask)
                require(
                    actual == masks
                    and region["count"] == len(masks)
                    and region["minimum"] == minimum
                    and region["when"] == formula,
                    "wrong guarded boundary",
                )
            if expected["regressed"] or expected["repaired"]:
                changes.append(
                    [order[i - 1], order[i], "regressed" if expected["regressed"] else "repaired"]
                )
        require(changes and changes[0][2] == "regressed", "no known first crossing")
        x = plan["probes"][ci * 2]
        clients.append(
            dict(
                id=c["id"],
                rule=x["origin"]["rule"],
                symbol=x["origin"]["symbol"],
                changes=changes,
                failed=states.count("fail"),
                blocked=blocked,
            )
        )
    return clients


def boundary(folder, plan, client):
    a, b, _ = client["changes"][0]
    revs = [r for r in plan["revisions"] if r["id"] in (a, b)]
    (selected,) = [c for c in plan["consumers"] if c["id"] == client["id"]]
    return dict(
        plan,
        revisions=revs,
        consumers=[selected],
        probes=[p for p in plan["probes"] if p["id"] in selected["probes"]],
    )


def inspect(name, folder):
    plan = comparison(name, folder)
    lock = HERE / "locks" / (name + ".lock")
    check_lock(name, lock.read_text(), VERSIONS)
    require(read(folder / "plan.json") == plan, "policy drift")
    clients = validate_history(folder, plan)
    if name == "serde_bytes":
        feature_edges.verify(read(folder / "feature-edges.json"))
    for c in clients:
        dest = folder / "first" / c["id"]
        receipt = validate(dest, [], False)
        d = read(dest / "report.json")
        require(
            d["family"]["plan"] == boundary(folder, plan, c)
            and receipt["audits"] == 4
            and receipt["comparisons"] == dict(regressed=1, retained=1)
            and d["mode"]["attribute"],
            "incomplete boundary",
        )
        w = d["comparisons"][0]["witnesses"][0]
        c.update(
            diagnostic=w["diagnostic"]["code"],
            causes=[
                dict(edit=e["edit"], file=e["file"], line=e["first"])
                for e in w["causes"]
                if e["verified"]
            ],
            boundary=sha(dest / "report.json"),
        )
    return dict(
        crate=name,
        clients=clients,
        versions=len(VERSIONS[name]),
        audits=2 * len(clients) * len(VERSIONS[name]),
        failures=sum(c["failed"] for c in clients),
        unresolved=2 * sum(len(c["blocked"]) for c in clients),
        lock=sha(lock),
        report=sha(folder / "check/report.json"),
    )


def check(binary, plan, folder, env, attribute=False):
    cmd = [
        binary,
        "check",
        plan,
        "--audit",
        "--max-witnesses",
        "512",
        "--max-checks",
        "8000",
        "--out",
        folder,
    ]
    if attribute:
        cmd.append("--attribute")
    proc = subprocess.run(cmd, env=env, text=True, capture_output=True)
    if proc.returncode != 1:
        print(proc.stdout[-720:], proc.stderr[-720:])
    require(proc.returncode == 1, "expected at least one failing client")
    with patch.dict(os.environ, env):
        validate(folder, [], True, edits=attribute)


def run(binary, name, folder, cache):
    folder.mkdir(exist_ok=False, parents=True)
    save(folder / "seed.json", initial(name, folder))
    with tempfile.TemporaryDirectory(prefix="bl-types-") as tmp:
        base = Path(tmp).resolve()
        env = vendor(name, base, cache, VERSIONS, HERE / "locks")
        nightly = dict(env, RUSTUP_TOOLCHAIN=NIGHTLY)
        stable = dict(env, RUSTUP_TOOLCHAIN=STABLE)
        subprocess.run(
            [
                binary,
                "discover",
                folder / "seed.json",
                "--out",
                folder / "discovery",
                "--inference",
            ],
            env=nightly,
            check=True,
        )
        if name == "serde_bytes":
            edges = feature_edges.run(base, VERSIONS[name], stable)
            save(folder / "feature-edges.json", edges)
            feature_edges.verify(edges)
        plan = comparison(name, folder)
        save(folder / "plan.json", plan)
        check(binary, folder / "plan.json", folder / "check", stable)
        out = subprocess.check_output([binary, "history", folder / "check", "--json"], env=stable)
        save(folder / "history.json", json.loads(out))
        for c in validate_history(folder, plan):
            path = folder / (c["id"] + ".json")
            save(path, boundary(folder, plan, c))
            check(binary, path, folder / "first" / c["id"], stable, True)
        save(folder / "receipt.json", inspect(name, folder))


def publish(name, folder):
    records = {}
    for p in sorted(folder.rglob("*")):
        key = p.relative_to(folder).as_posix()
        if (
            not p.is_file()
            or p.suffix not in (".json", ".toml", ".lock", ".rs")
            or key.startswith("check/witnesses/")
        ):
            continue
        records[key] = p.read_text()
    data = json.dumps(records, separators=(",", ":")).encode()
    require(
        not any(x in data for x in (b"github_pat_", b"ghp_", b"/Users/", b"BEGIN PRIVATE KEY")),
        "private data",
    )
    encoded = base64.b64encode(zlib.compress(data, 9)).decode()
    for n in range(0, len(encoded), 2400):
        print("INTERVAL_DATA", name, n // 2400, encoded[n : n + 2400])
    print("INTERVAL_SHA", name, hashlib.sha256(data).hexdigest(), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--binary", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--case", choices=list(VERSIONS))
    p.add_argument("--emit", action="store_true")
    args = p.parse_args()
    for n in [args.case] if args.case else VERSIONS:
        directory = args.out.resolve() / n
        if args.binary:
            run(args.binary.resolve(), n, directory, args.cache)
        r = inspect(n, directory)
        require(r == read(directory / "receipt.json"), "wrong chronology")
        print(
            "INTERVALS",
            n,
            r["audits"],
            r["failures"],
            [(w["rule"], w["changes"], len(w["causes"])) for w in r["clients"]],
            flush=True,
        )
        if args.emit:
            publish(n, directory)
