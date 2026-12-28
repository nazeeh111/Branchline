#!/usr/bin/env python3
"""Check the CLI's feature counts by enumerating the saved Pulse example."""

import argparse
import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zlib
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation"))
from query_graph import check_all, crosscheck, read  # noqa: E402
from verify import require, validate  # noqa: E402


def invoke(binary, folder, *indices):
    return json.loads(
        subprocess.check_output([binary, "trace", folder, *map(str, indices), "--json"])
    )


def location(folder, i):
    return folder / "query-graphs" / f"{i}.json"


def coverage(report, run, graph, node):
    table = report["family"]["decision_nodes"]
    plan = report["family"]["plan"]

    def holds(root, mask):
        while root >= 2:
            test = table[root - 2]
            root = test["on" if mask & (1 << test["var"]) else "off"]
        return root == 1

    counts = defaultdict(set)
    for i in graph["groups"][node["group"]]:
        d = run["compiler_reads"][i]
        client = plan["consumers"][d["client"]]["id"]
        masks = range(1 << len(plan["features"]))
        counts[client].update(m for m in masks if holds(d["guard"], m))
    return {client: len(masks) for client, masks in counts.items()}


def check_cli(binary, folder):
    data = read(folder / "report.json")
    proof = validate(folder, [], False)
    files = read(folder / "providers.json")
    counts = check_all(folder, data)
    require(
        proof["audits"] == 120
        and proof["comparisons"] == dict(retained=77, regressed=3)
        and crosscheck(folder, data, files) == counts["owners"],
        "unexpected example",
    )
    rows = invoke(binary, folder)["batches"]
    require(
        [row["run"] for row in rows] == [r["id"] for r in data["runs"] if r.get("query_graph")],
        "CLI missed a compiler session",
    )
    shared = loaded = 0
    sample = None
    for row in rows:
        i = row["run"]
        graph = read(location(folder, i))
        run = data["runs"][i]
        require(
            row["roots"] == graph["roots"] and row["summary"] == run["query_graph"], "wrong roots"
        )
        nodes = graph["nodes"]
        # At least one CLI lookup per distinct group, plus every typeck root.
        representatives = {n["group"]: j for j, n in enumerate(nodes)}
        ids = sorted(set(representatives.values()) | {q["typeck"] for q in graph["roots"]})
        for j in ids:
            n = nodes[j]
            answer = invoke(binary, folder, i, j)["batches"][0]["node"]
            expected = coverage(data, run, graph, n)
            require(
                {r["client"]: r["count"] for r in answer["demand"]} == expected
                and answer["dependencies"] == n["dependencies"]
                and answer["used_by"] == [k for k, p in enumerate(nodes) if j in p["dependencies"]],
                "guard count or edge mismatch",
            )
            if n["kind"] == "typeck" and answer["provider_calls"] == 0:
                require(answer["loaded"], "missing load")
                loaded += 1
            if len(expected) > 1:
                shared += 1
                if sample is None and n["kind"] == "typeck":
                    sample = (i, j, expected)
    require(
        shared and loaded == counts["typeck_loaded"] and sample, "missing example of shared work"
    )
    print("TRACE_LOOKUP", sample, "shared lookups", shared, "owner loads", loaded, flush=True)
    return counts


def rejects(binary, folder):
    with tempfile.TemporaryDirectory(prefix="bl-graph-test-") as tmp:
        root = Path(tmp)
        shutil.copytree(folder / "query-graphs", root / "query-graphs")
        for kind in (
            "edge",
            "guard",
            "omitted",
            "provider",
            "binding",
            "totals",
            "identity",
            "duplicate",
            "load",
        ):
            graph = read(location(folder, 0))
            report = read(folder / "report.json")
            if kind == "edge":
                graph["nodes"][0]["dependencies"] = [0]
            elif kind == "guard":
                graph["groups"][0] = []
            elif kind == "omitted":
                graph["roots"].pop()
            elif kind == "provider":
                graph["roots"][0]["typeck_calls"] += 1
            elif kind == "binding":
                report["runs"][0]["compiler_reads"][0]["guard"] = 0
            elif kind == "totals":
                report["runs"][0]["query_graph"]["nodes"] += 1
            elif kind == "identity":
                graph["run"] = 1
            elif kind == "duplicate":
                graph["roots"][1]["query"] = graph["roots"][0]["query"]
            elif kind == "load":
                graph["nodes"][graph["roots"][0]["typeck"]]["loaded"] = True
            location(root, 0).write_text(json.dumps(graph))
            (root / "report.json").write_text(json.dumps(report))
            proc = subprocess.run([binary, "trace", root, "0", "--json"], capture_output=True)
            require(proc.returncode == 2, f"CLI accepted {kind} or crashed: {proc.returncode}")
            try:
                validate(root, [], False)
            except (ValueError, KeyError, TypeError):
                continue
            raise ValueError(f"verifier accepted {kind}")
    print("Rejected nine altered graphs and bindings in both readers")


def verify_export(folder):
    if not (folder / "receipt.json").exists():
        return
    paths = [folder / name for name in ("report.json", "providers.json", "study.json")]
    paths.extend(sorted((folder / "query-graphs").glob("*.json")))
    records = {str(f.relative_to(folder)): f.read_text() for f in paths}
    data = json.dumps(records, separators=(",", ":"), sort_keys=True).encode()
    require(
        hashlib.sha256(data).hexdigest() == read(folder / "receipt.json")["pulse_export_sha256"],
        "saved Pulse trace drift",
    )


def emit(folder):
    # Only the small public Pulse fixture is needed to try the inspector.
    paths = [
        folder / "report.json",
        folder / "providers.json",
        *sorted((folder / "query-graphs").glob("*.json")),
    ]
    files = {str(f.relative_to(folder)): f.read_text() for f in paths}
    files["study.json"] = (folder.parent / "summary.json").read_text()
    raw = json.dumps(files, separators=(",", ":"), sort_keys=True).encode()
    require(
        all(
            m not in raw
            for m in [
                b"/home/",
                b"/Users/",
                b"/tmp/",
                b"ghp_",
                b"github_pat_",
                b"BEGIN PRIVATE KEY",
            ]
        ),
        "nonportable sample",
    )
    encoded = base64.b64encode(zlib.compress(raw, 9)).decode()
    for start in range(0, len(encoded), 2400):
        print("PULSE_GRAPH", start // 2400, encoded[start : start + 2400])
    print("PULSE_GRAPH_DIGEST", hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("binary", type=Path)
    p.add_argument("pulse", type=Path)
    p.add_argument("--emit", action="store_true")
    args = p.parse_args()
    verify_export(args.pulse)
    print(check_cli(args.binary, args.pulse))
    rejects(args.binary, args.pulse)
    if args.emit:
        emit(args.pulse)
