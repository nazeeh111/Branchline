#!/usr/bin/env python3
"""Exercise the exact composite action entry point on working, broken, and unselected builds."""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from verify import ROOT, require


def attempt(binary, parent, name, status, **override):
    dial = ROOT / "examples/dial"
    dest = parent / name
    output = parent / (name + ".out")
    summary = parent / (name + ".md")
    env = dict(
        os.environ,
        BRANCHLINE_BINARY=str(binary),
        BL_BASELINE=str(dial / "original"),
        BL_LIBRARY=str(dial / "candidate"),
        BL_FROM="",
        BL_FEATURES="",
        BL_VARY="panel",
        BL_SUPPORT="",
        BL_TARGET="",
        BL_DOWNSTREAM=str(dial / "display"),
        BL_CALLERS="",
        BL_DISCOVERY="auto",
        BL_NO_DEFAULT_FEATURES="false",
        BL_ALLOW_BUILD_SCRIPT="false",
        BL_MIGRATE="false",
        BL_MAX_CHECKS="512",
        BL_MAX_WITNESSES="8",
        BL_TRACE_BUDGET="",
        BL_OUTPUT=str(dest),
        GITHUB_OUTPUT=str(output),
        GITHUB_STEP_SUMMARY=str(summary),
    )
    env.update(override)
    proc = subprocess.run(
        [sys.executable, "-IB", ROOT / "preflight/run.py"],
        env=env,
        text=True,
        capture_output=True,
        timeout=1800,
    )
    require(proc.returncode == status, proc.stderr[-420:] + proc.stdout[-380:])
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    require(
        values
        == {
            "exit-code": str(status),
            "regressions": str(int(status == 1)),
            "unresolved": str(2 if name == "limit" else 0),
            "verified-patch": "true" if status == 1 else "false",
            "minimal": "false",
            "verified-migrations": "1" if name == "migration" else "0",
        },
        f"{name} action outputs {values}",
    )
    require(
        not summary.exists()
        if status == 2
        else summary.read_bytes() == (dest / "summary.md").read_bytes(),
        "summary differs",
    )
    print(name, values, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    binary = parser.parse_args().binary.resolve()
    with tempfile.TemporaryDirectory(prefix="branchline gate ") as tmp:
        root = Path(tmp)
        attempt(binary, root, "conflict", 2, BL_FROM="HEAD")
        attempt(binary, root, "invalid", 2, BL_ALLOW_BUILD_SCRIPT="yes")
        attempt(binary, root, "mixed", 2, BL_CALLERS="let _ = 3;")
        attempt(binary, root, "limit", 3, BL_MAX_CHECKS="1")
        attempt(binary, root, "retained", 0, BL_VARY="")
        attempt(
            binary,
            root,
            "snippets",
            0,
            BL_DOWNSTREAM="",
            BL_VARY="",
            BL_CALLERS="let _ = 1;\nlet _ = 2;",
        )
        attempt(binary, root, "regression", 1)
        attempt(binary, root, "migration", 1, BL_MIGRATE="true")
