#!/usr/bin/env python3
"""Validate published build evidence without network access or a Rust toolchain."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

import scale_summary
from revisions import expectation, inputs
from table import markdown, summarize
from verify import require, validate

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULTS = HERE / "results"


def read(file):
    return json.loads(file.read_text())


def tool(name, folder):
    return subprocess.check_output([sys.executable, HERE / f"{name}.py", folder], text=True)


def archived(directory):
    manifest = read(HERE / "archives.json")
    for kind, spec in manifest.items():
        path = directory / f"branchline-0.1.0-{kind}.zip"
        require(
            hashlib.sha256(path.read_bytes()).hexdigest() == spec["sha256"], f"wrong digest: {kind}"
        )
        with ZipFile(path) as archive:
            require(
                archive.testzip() is None
                and archive.read("commit.txt").decode().strip() == spec["commit"],
                f"wrong archive: {kind}",
            )
            names = archive.namelist()
            require(
                len(names) == len(set(names))
                and all(
                    not Path(name).is_absolute()
                    and ".." not in Path(name).parts
                    and "\\" not in name
                    for name in names
                ),
                "unexpected archive paths",
            )
            if kind in ("revisions", "rejected-history"):
                with tempfile.TemporaryDirectory(prefix="branchline-proof-") as tmp:
                    archive.extractall(tmp)
                    if kind == "revisions":
                        tool("revisions", Path(tmp))
                        for name in (
                            "summary.json",
                            "plan.json",
                            "incremental/frontier.json",
                            "commit.txt",
                        ):
                            require(
                                archive.read(name)
                                == (RESULTS / "revisions" / Path(name).name).read_bytes(),
                                "revision summary differs",
                            )
                    else:
                        try:
                            validate(Path(tmp) / "protoc-gen-prost", [], False)
                        except ValueError as error:
                            require(
                                "intervention changed the input" in str(error)
                                or "slice dropped an input" in str(error),
                                "unexpected preliminary failure",
                            )
                        else:
                            raise ValueError("the known feature mismatch was accepted")
            elif spec["tree"]:
                tree = ROOT / spec["tree"]
                for name in names:
                    if not name.endswith((".html", "/")):
                        require(
                            archive.read(name) == (tree / name).read_bytes(),
                            f"{kind}/{name} differs",
                        )
        print("Verified archive", kind, spec["sha256"][:12])


def tables():
    scale_summary.check()
    for name in ["linux", "release"]:
        tree = RESULTS / name
        computed = summarize(tree, 3, ["hack", "workspace"])
        require(
            computed == read(tree / "summary.json")
            and markdown(computed) == (tree / "RESULTS.md").read_text(),
            f"{name} table drift",
        )
        print(name, "15 trials matched both controls")
    apple = subprocess.check_output([sys.executable, HERE / "apple.py"], text=True)
    require(apple == (RESULTS / "APPLE.md").read_text(), "Apple results changed")
    print("Apple Silicon cross-check matched")
    print(tool("history", RESULTS / "history"), end="")
    print(tool("search", HERE / "findings"), end="")
    for mode in ("plain", "incremental"):
        data = validate(RESULTS / "native" / mode, [], False)
        require(
            data["audits"] == 120 and data["comparisons"] == {"regressed": 3, "retained": 77},
            "native observations changed",
        )
        print(mode, data)
    tree = RESULTS / "revisions"
    inputs(tree, False)
    expected = expectation()
    sizes = {k: len(v) for k, v in expected.items()}
    data = read(tree / "summary.json")
    require(
        data["regressions"] == sizes and data["incremental"]["checks"]["audits"] == 544,
        "revision summary changed",
    )
    frontier = read(tree / "frontier.json")
    require({c["id"] for c in frontier["candidates"]} == set(sizes), "wrong candidate list")
    for row in frontier["candidates"]:
        require(
            row["confirmed"] == sizes[row["id"]]
            and {r["candidate"] for r in row["strictly_better"]}
            == {c for c, v in expected.items() if v < expected[row["id"]]},
            "incorrect revision dominance",
        )
    print("16 revisions matched the independent mutation model")


def studies():
    # The Windows-only lock differences are reported separately. Compare the
    # actual status and edge sequences, including the two dependency exclusions.
    arrow = HERE / "arrow"
    base = read(arrow / "released.json")
    new = read(arrow / "investigation.json")
    require(
        [r["arrow_arith"] for r in base["results"]] == ["54.2.0", "54.2.1", "54.3.0"]
        and [[s["status"] for s in r["sides"]] for r in base["results"]]
        == [["pass", "fail"], ["pass", "unknown"], ["unknown", "pass"]]
        and [r["exit"] for r in base["results"]] == [1, 3, 3],
        "release holdout receipt drift",
    )
    (record,) = new["results"]
    require(
        record["sides"] == base["results"][0]["sides"]
        and record["active_registry_sha256"] == base["results"][0]["active_registry_sha256"]
        and record["active_registry_count"] == 33
        and record["diagnostic"]["line"] == 92
        and record["project"]["repair"]["replacement"] == "ChronoDateExt::quarter(&d)"
        and record["project"]["edit"]["verified"]
        and new["discovery"]["explanation"]["edit"]["verified"],
        "investigation receipt drift",
    )
    inventory = read(RESULTS / "history/inventory.json")
    require(
        inventory["independent"]["comparisons"] == dict(regressed=9, retained=9)
        and inventory["independent"]["builds"] == dict(passed=18, failed=9),
        "inventory drift",
    )
    observations = read(RESULTS / "observations/summary.json")
    for case, n in [("pulse", 36), ("once_cell", 8)]:
        for variant in ("fresh", "incremental", "no-probes"):
            current = observations[f"{case}-{variant}"]
            require(
                current["evidence"]["builds"] == {"passed": n}
                and current["evidence"]["audits"] == n,
                "observed clients changed",
            )
            if variant == "incremental":
                require(
                    current["rows"] == observations[case + "-fresh"]["rows"], "observation drift"
                )
            if case == "once_cell":
                require(
                    current["rows"][0]["resolutions"] == [["std::clone::Clone::clone"]] * 2,
                    "missing Clone observation",
                )
            changed = [d for row in current["rows"] for d in row["observation"]["differences"]]
            require(
                len(changed) == (1 if case == "once_cell" else 2)
                and all(
                    d["condition"]["count"] == 2
                    and (
                        d["example"] is None
                        if variant == "no-probes"
                        else d["example"]["diagnostic"]["code"] == "E0308"
                    )
                    for d in changed
                ),
                "changed method observations",
            )
    print("Checked the Arrow, workspace inventory and inference receipts")
    wide = RESULTS / "wide"
    tool("wide", wide)
    a, b = [read(wide / path) for path in ("summary.json", "linux.json")]
    for mode in ("complete", "limited", "unconfirmed", "exhausted"):
        for run in (a, b):
            require(len(run[mode].pop("report_sha256")) == 64, "missing host digest")
    require(
        a == b
        and a["control"] == dict(assignments=256, cargo_checks=512, failed=87, disagreements=0),
        "host result summaries differ",
    )
    print("Recomputed the four wide certificates and checked the fixed Cargo sample")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--archives", type=Path, help="also verify every release evidence ZIP in this directory"
    )
    args = parser.parse_args()
    tables()
    studies()
    if args.archives:
        archived(args.archives)
    print("All selected evidence checks passed.")
