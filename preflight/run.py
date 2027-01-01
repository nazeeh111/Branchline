#!/usr/bin/env python3
"""Entry point for the release preflight action on trusted inputs."""

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evaluation/isolate"))
from preflight import verify


def setting(name):
    return os.environ["BL_" + name.replace("-", "_").upper()]


def main(result):
    base, ref, library = map(setting, ("baseline", "from", "library"))
    if bool(base) == bool(ref):
        raise ValueError("Specify exactly one of baseline or from.")
    args = [os.environ["BRANCHLINE_BINARY"], "preflight"]
    if not library:
        raise ValueError("Missing candidate library")
    if base:
        args.extend([str(Path(base).resolve(strict=True)), str(Path(library).resolve(strict=True))])
    else:
        args.extend([str(Path(library).resolve(strict=True)), "--from", ref])
    for name, flag in (("downstream", "--downstream"), ("callers", "--caller")):
        for line in setting(name).splitlines():
            if line.strip():
                args.extend([flag, line])
    discovery = setting("discovery")
    if discovery != "auto":
        args.append({"syntax": "--syntax", "add": "--discover"}[discovery])
    for flag in ("allow-build-script", "no-default-features", "migrate"):
        if setting(flag) == "true":
            args.append("--" + flag)
        elif setting(flag) != "false":
            raise ValueError("Expected true or false for " + flag)
    for name in (
        "features",
        "vary",
        "support",
        "target",
        "max-checks",
        "max-witnesses",
        "trace-budget",
    ):
        if value := setting(name):
            args.extend(["--" + name, value])
    out = Path(setting("output")).resolve()
    if out.exists():
        raise ValueError("Select a new report path.")
    code = subprocess.run([*args, "--out", out]).returncode
    if code not in (0, 1, 3, 4):
        return 2
    d = verify(out)
    if d["exit"] != code:
        raise ValueError("preflight exit and report disagree")
    gate = d.get("combined") or {}
    verified = gate.get("file") == "combined.patch"
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
        f.write((out / "summary.md").read_text())
    result.update(
        {
            "regressions": d["regressions"],
            "unresolved": d["unresolved"],
            "verified-patch": str(verified).lower(),
            "verified-migrations": sum(1 for m in d.get("migrations", []) if m["file"]),
            "minimal": str(verified and bool(gate.get("minimal"))).lower(),
        }
    )
    return code


if __name__ == "__main__":
    results = {
        "exit-code": 2,
        "regressions": 0,
        "unresolved": 0,
        "verified-patch": "false",
        "verified-migrations": 0,
        "minimal": "false",
    }
    try:
        results["exit-code"] = main(results)
    except Exception as error:
        print("Preflight failed.", error, file=sys.stderr)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
        for k, v in results.items():
            print(f"{k}={v}", file=f)
    sys.exit(results["exit-code"])
