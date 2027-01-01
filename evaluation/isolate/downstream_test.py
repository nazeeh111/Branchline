#!/usr/bin/env python3
"""Check whole Cargo libraries, interacting failures and missing dependencies."""

import argparse
import subprocess
from pathlib import Path

from preflight_test import create, run
from sources import snapshot
from verify import require


def client(root, name, code, features="", optional=False):
    (root / "src").mkdir(parents=True)
    edge = 'package="telemetry",version="1",features=["compact"]'
    if optional:
        edge += ",optional=true"
    (root / "Cargo.toml").write_text(
        f'[workspace]\n[package]\nname="{name}"\nversion="1.0.0"\nedition="2021"\n'
        f"[dependencies]\nmonitor={{{edge}}}\n[features]\n{features}"
    )
    (root / "src/lib.rs").write_text("mod metrics;\n")
    (root / "src/metrics.rs").write_text(code)


def project_cases(args):
    args.out.mkdir(parents=True)
    before, after = args.out / "before", args.out / "after"
    create(before, False)
    create(after, True)
    paths = [before, after]
    legacy, other, modern, disabled = [
        args.out / name for name in ("old client", "other", "new client", "inactive")
    ]
    client(
        legacy,
        "factory-screen",
        """#[cfg(feature="panel")]
pub trait Screen {
    fn pixel() -> u8 {
        monitor::channel()
    }
}
#[cfg(feature="detail")]
pub fn size() -> u32 {
    monitor::width()
}
""",
        "panel=[]\ndetail=[]\nwire=[]\n",
    )
    client(other, "telemetry-archive", "pub fn save() -> u8 {monitor::untouched()}\n", "wire=[]\n")
    client(modern, "new-screen", "pub fn data() -> u16 {monitor::channel()}\n")
    client(disabled, "inactive-screen", "pub fn data() -> u8 {1}\n", optional=True)
    snapshots = {root: snapshot(root) for root in [before, after, legacy, other, modern, disabled]}
    matrix = [
        "--downstream",
        legacy,
        "--downstream",
        other,
        "--vary",
        "panel,detail",
        "--features",
        "wire",
        "--no-default-features",
    ]
    record = run(args, "joint", paths, matrix, 1)
    rows = record["comparisons"]
    search = record["search"]
    patch = record["combined"]
    require(
        "telemetry::channel()" in rows[1]["observation"]["reduced"]
        and "telemetry::width()" in rows[2]["observation"]["reduced"],
        "lost a typed return-value witness",
    )
    require(
        record["method"] == "projects"
        and len(rows) == 5
        and record["regressions"] == 3
        and not record["unresolved"]
        and all("wire" in r["features"] for r in rows)
        and rows[-1]["features"] == ["wire"]
        and all(r["project"] and not r["project"]["default_features"] for r in rows)
        and not record["traces"],
        "client features did not respect the two package boundaries",
    )
    require(
        patch["file"] == "combined.patch"
        and patch["minimal"]
        and patch["rejected_subsets"] == 3
        and len(patch["edits"]) == 2
        and len(patch["runs"]) == 15
        and len(search["basis"]) == 3
        and search["solution"] == patch["edits"]
        and not any(
            "untouched" in line
            for line in patch["diff"].splitlines()
            if line.startswith(("+", "-"))
        ),
        "failed to isolate the two declarations while preserving the third change",
    )
    require(
        any(
            len(r["diagnostics"]) == 2
            and all(d.get("source_path") == "src/metrics.rs" for d in r["diagnostics"])
            for r in patch["runs"]
        )
        and all(
            r["dependency_edge"] and " -> monitor (telemetry 1.0.0)" in r["dependency_edge"]
            for r in patch["runs"]
        ),
        "unverified dependency alias or lost secondary diagnostic",
    )
    print(
        "Proved strict-subset minimality across five builds with an overlapping failure", flush=True
    )
    target = ["--downstream", legacy, "--vary", "panel,detail", "--support", "panel && detail"]
    limited = run(args, "limited", paths, [*target, "--trace-budget", "1"], 1)
    require(
        limited["combined"]["file"] == "combined.patch"
        and not limited["combined"]["minimal"]
        and len(limited["search"]["runs"]) == 1,
        "one feasible selection was mistaken for a minimality proof",
    )
    incompatible = run(
        args, "veto", paths, ["--downstream", legacy, "--downstream", modern, "--vary", "panel"], 1
    )
    require(
        any(r["repaired"] for r in incompatible["comparisons"])
        and not incompatible["combined"]["file"]
        and not (args.out / "veto/combined.patch").exists()
        and incompatible["search"]["complete"]
        and len(incompatible["search"]["attempts"]) == 7,
        "claimed a globally safe intervention with incompatible return types",
    )
    conflict = incompatible["search"]["conflict"]
    require(
        conflict["clients"] == [1, 2] and conflict["minimal"] and len(conflict["relaxations"]) == 2,
        "missed minimal incompatibility",
    )
    absent = run(args, "absent", paths, ["--downstream", disabled], 3)
    require(
        absent["unresolved"] == 1 and not absent.get("combined"), "missing normal edge was counted"
    )
    ok = run(args, "preserved", paths, ["--downstream", other], 0)
    require(ok["comparisons"][0]["retained"] == 1, "lost an existing passing project")
    for arg in (
        ["--vary", "bogus"],
        ["--features", "unknown"],
        ["--caller", "api::channel();"],
        ["--downstream", legacy],
    ):
        proc = subprocess.run(
            [
                args.binary,
                "preflight",
                *paths,
                "--downstream",
                legacy,
                *arg,
                "--out",
                args.out / f"invalid-{arg[0]}",
            ],
            text=True,
            capture_output=True,
            timeout=300,
        )
        require(proc.returncode == 2 and proc.stderr, "invalid downstream request was accepted")
    require(
        all(snapshot(root) == data for root, data in snapshots.items()), "input package changed"
    )
    print(
        "Verified downstream controls, limits, inactive dependencies and original trees", flush=True
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.binary = args.binary.resolve()
    project_cases(args)
