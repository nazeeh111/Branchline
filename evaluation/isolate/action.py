#!/usr/bin/env python3
"""Exercise the source action's actual Bash entrypoint and output contract."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from verify import ROOT, require, validate


def attempt(binary, base, case, expected, **options):
    folder = base / case
    folder.mkdir()
    out = folder / "status"
    summary = folder / "summary"
    env = dict(
        os.environ,
        BINARY=str(binary),
        LIBRARY=str(ROOT / "examples/dispatch/after"),
        REVISION="",
        BASELINE=str(ROOT / "examples/dispatch/before"),
        PROBE="let _: String = api::Packet.to_string();",
        WITNESS="",
        FEATURES="",
        VARY="fast,rescue",
        SUPPORT="",
        TRIPLE="",
        WITHOUT_DEFAULTS="false",
        SOURCE_ONLY="false",
        SPLIT="",
        HUNKS="false",
        ITEMS="false",
        BUILD_SCRIPT="false",
        PATCH="true",
        DRIVER="",
        AUDIT="true",
        BUDGET="160",
        OUTPUT=str(folder / "output folder"),
        GITHUB_OUTPUT=str(out),
        GITHUB_STEP_SUMMARY=str(summary),
        GITHUB_ACTION_PATH=str(ROOT / "isolate"),
    )
    env.update(options)
    proc = subprocess.run(
        ["bash", ROOT / "isolate/check.sh"], env=env, timeout=1800, capture_output=True, text=True
    )
    require(proc.returncode == expected, proc.stderr[-760:] + proc.stdout[-300:])
    values = dict(row.split("=", 1) for row in out.read_text().splitlines())
    require(len(out.read_text().splitlines()) == 2, "duplicate action result")
    if expected == 2:
        require(
            values == {"exit-code": "2", "verified-patches": "0"} and not summary.exists(),
            "invalid command advertised success",
        )
        return
    require(values["exit-code"] == str(expected), "exit mismatch")
    destination = Path(env["OUTPUT"])
    report = validate(json.loads((destination / "report.json").read_text()))
    require(summary.read_bytes() == (destination / "summary.md").read_bytes(), "summary mismatch")
    if expected == 1:
        require(
            values["verified-patches"] == "2" and len(report["patches"]) == 2,
            "no confirmed rollbacks",
        )
        for p in report["patches"]:
            require(
                len(p["trials"]) == 12 and (destination / p["file"]).read_text() == p["diff"],
                "unbound rollback",
            )
    else:
        require(values["verified-patches"] == "0", "unexpected confirmation")
    print(case, values)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve()
    with tempfile.TemporaryDirectory(prefix="source action ") as tmp:
        root = Path(tmp).resolve()
        attempt(binary, root, "conflict", 2, REVISION="HEAD")
        attempt(binary, root, "flag", 2, AUDIT="sometimes")
        attempt(binary, root, "granularity", 2, ITEMS="true", HUNKS="true")
        attempt(binary, root, "incomplete", 3, BUDGET="2")
        attempt(binary, root, "pass", 0, VARY="", PATCH="false", ITEMS="true")
        attempt(binary, root, "regression", 1)
