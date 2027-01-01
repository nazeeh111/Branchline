#!/usr/bin/env python3
"""Compare release constraints and generate a reversible client migration for two JSON versions."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from migration_runtime import run_tests
from verify import ROOT, require

from preflight import verify

sys.path.insert(0, str(ROOT / "evaluation"))
from fetch import materialize, tree

# These are tagged sources. Only the controlled migration has a widened
# itoa requirement. Everything else in the two client sources stays intact.
INPUTS = [
    ("itoa", "0.4.8"),
    ("itoa", "1.0.1"),
    ("serde_json", "1.0.39"),
    ("serde_json", "1.0.72"),
    ("ryu", "0.2.8"),
]


def prepare(dest, cache):
    dest.mkdir(parents=True)
    pins = json.loads((ROOT / "evaluation/corpus.lock.json").read_text())
    for crate, version in INPUTS:
        (pin,) = [p for p in pins if p["package"] == crate and p["version"] == version]
        materialize(pin, cache, directory=dest)
    # A local directory source makes only the dependencies in Branchline's
    # lockfile plus the authenticated historical ryu source available.
    vendor = dest / "vendor"
    subprocess.run(
        [
            "cargo",
            "vendor",
            "--locked",
            "--offline",
            "--respect-source-config",
            "--versioned-dirs",
            vendor,
        ],
        cwd=ROOT,
        check=True,
        timeout=600,
    )
    extra = vendor / "ryu-0.2.8"
    shutil.copytree(dest / extra.name, extra)
    (extra / ".cargo-checksum.json").write_text(json.dumps({"files": tree(extra), "package": None}))
    cargo = dest / "cargo"
    cargo.mkdir()
    (cargo / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="test-source"\n[source.test-source]\ndirectory='
        + json.dumps(str(vendor))
        + "\n"
    )
    for version in ("1.0.39", "1.0.72"):
        old = dest / f"serde_json-{version}"
        # Changing this exact bound is the sole migration intervention.
        new = dest / f"window-{version}"
        original = (old / "Cargo.toml").read_text()
        require(original.count('"0.4.3"') == 1, "unexpected consumer requirement")
        shutil.copytree(old, new)
        (new / "Cargo.toml").write_text(original.replace('"0.4.3"', '">=0.4.3, <=1.0.1"'))
        initial = tree(old)
        current = tree(new)
        changed = {key for key, digest in initial.items() if current.get(key) != digest}
        require(changed == {"Cargo.toml"} and initial.keys() == current.keys(), "client drift")


def analyze(binary, out, client, case, want):
    source = out / "sources"
    dest = out / case
    command = [
        binary,
        "preflight",
        source / "itoa-0.4.8",
        source / "itoa-1.0.1",
        "--downstream",
        source / client,
        "--vary",
        "arbitrary_precision",
        "--allow-build-script",
        "--trace-budget",
        "1",
        "--migrate",
        "--out",
        dest,
    ]
    code = subprocess.run(command, timeout=14400).returncode
    require(code == want, f"{case} returned {code}")
    data = verify(dest, compile_projects=True)
    require(len(data["comparisons"]) == 2 and data["exit"] == want, "unexpected coverage")
    if want != 1:
        require(not data["migrations"], "unexpected migration")
        require(data["unresolved"] == (2 if want == 3 else 0), "incorrect resolution gap")
        return
    require(data["regressions"] == 2 and not data["unresolved"], "expected two confirmed losses")
    for r in data["comparisons"]:
        evidence = r["observation"]
        require(
            len(evidence["errors"]) == 8
            and all(
                e["code"] == "E0425" and e["source_path"] == "src/ser.rs"
                for e in evidence["errors"]
            ),
            "lost a serializer call",
        )
        require(
            evidence["reduced"] == "itoa::write(&mut Vec::<u8>::new(), 1u8)",
            "lost the minimal reproduction",
        )
    (gate,) = data["migrations"]
    require(
        gate["file"] == "migration-000.patch"
        and len(gate["changes"]) == 9
        and len(gate["adapters"]) == 1
        and len(gate["runs"]) == 12,
        "incomplete migration control",
    )
    return gate


def main(args):
    out = args.out.resolve()
    binary = args.binary.resolve(strict=True)
    out.mkdir(parents=True)
    prepare(out / "sources", args.cache)
    os.environ.update(CARGO_HOME=str(out / "sources/cargo"), CARGO_NET_OFFLINE="true")
    analyze(binary, out, "serde_json-1.0.72", "excluded", 3)
    analyze(binary, out, "window-1.0.72", "compatible", 0)
    gate = analyze(binary, out, "window-1.0.39", "migration", 1)
    report = out / "migration"
    comparison = json.loads((report / "check/report.json").read_text())
    run_tests(out / "runtime", report, gate, comparison)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--cache", type=Path)
    main(parser.parse_args())
