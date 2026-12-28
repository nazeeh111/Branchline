#!/usr/bin/env python3
"""Exercise type observations on originally compatible clients with two compiler modes."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from verify import require, validate

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "pulse": ROOT / "examples/pulse/observed.json",
    "once_cell": ROOT / "evaluation/plans/once_cell-observed.json",
}


def inspect(folder, name, execute, budget=True):
    payload = (folder / "report.json").read_bytes()
    data = json.loads(payload)
    evidence = validate(folder, [], execute)
    builds = 36 if name == "pulse" else 8
    require(
        data["exit"] == 0
        and evidence["builds"] == {"passed": builds}
        and evidence["audits"] == builds
        and not data["counts"]["regressions"],
        "generated clients altered the original outcomes",
    )
    found = []
    rows = []
    for row in data["comparisons"]:
        obs = row["observation"]
        n = 0 if row["candidate"] == "preserve" else 2
        require(obs["changed"]["count"] == n, "wrong changed region")
        rows.append(
            dict(
                client=row["client"],
                candidate=row["candidate"],
                retained=row["retained"]["count"],
                observation=obs,
            )
        )
        for delta in obs["differences"]:
            example = delta["example"]
            if name == "once_cell":
                calls = []
                for side in ("old_run", "new_run"):
                    run = data["runs"][delta[side]]
                    (receipt,) = [r for r in run["compiler_reads"] if r["query"] == delta["query"]]
                    calls.append(receipt["resolutions"])
                require(calls == [["std::clone::Clone::clone"]] * 2, "Clone resolution changed")
                rows[-1]["resolutions"] = calls
            expected = ("slot", "u16", "u8") if name == "pulse" else ("clone", "ref", "adt")
            require(
                (delta["site"]["name"], delta["site"]["shape"], delta["now"]) == expected,
                "wrong method category",
            )
            require(bool(example) == budget, f"unexpected type probe result {delta}")
            if example:
                require(example["diagnostic"]["code"] == "E0308", "unexpected generated diagnostic")
                found.append(example["path"])
    require(
        len(set(found)) == ((2 if name == "pulse" else 1) if budget else 0),
        "wrong number of generated failures",
    )
    return dict(report_sha256=hashlib.sha256(payload).hexdigest(), evidence=evidence, rows=rows)


def negative(folder):
    path = folder / "report.json"
    original = path.read_bytes()
    for field in ("now", "probe", "missing", "condition"):
        data = json.loads(original)
        obs = data["comparisons"][0]["observation"]
        diff = obs["differences"][0]
        if field == "now":
            diff["now"] = "bool"
        elif field == "probe":
            diff["example"]["body"] = "let _ = false;"
        elif field == "missing":
            obs["differences"].clear()
        else:
            diff["condition"]["root"] = 1
        try:
            path.write_text(json.dumps(data))
            validate(folder, [], False)
        except ValueError as exc:
            print("Rejected", field, str(exc))
        else:
            raise ValueError(f"accepted {field} mutation")
        finally:
            path.write_bytes(original)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--driver", type=Path)
    args = parser.parse_args()
    if bool(args.binary) != bool(args.driver):
        parser.error("provide both --binary and --driver to regenerate")
    if args.binary:
        args.out.mkdir(parents=True, exist_ok=False)
    summary = {}
    for name, plan in CASES.items():
        for mode, opts in [
            ("fresh", []),
            ("incremental", ["--incremental"]),
            ("no-probes", ["--max-witnesses", "0"]),
        ]:
            key = name + "-" + mode
            out = args.out / key
            if args.binary:
                cmd = [
                    args.binary,
                    "check",
                    plan,
                    "--out",
                    out,
                    "--driver",
                    args.driver,
                    "--observe-types",
                    "--audit",
                    *opts,
                ]
                proc = subprocess.run(cmd)
                print((out / "summary.md").read_text()[:2500], flush=True)
                proc.check_returncode()
            result = inspect(out, name, bool(args.binary), mode != "no-probes")
            if mode == "incremental":
                require(
                    result["rows"] == summary[name + "-fresh"]["rows"],
                    "fresh and incremental observations differ",
                )
            if mode == "fresh" and args.binary:
                negative(out)
            summary[key] = result
            print("TYPE_RESULT", key, json.dumps(result, separators=(",", ":")), flush=True)
    file = args.out / "summary.json"
    if args.binary:
        file.write_text(json.dumps(summary, indent=2) + "\n")
    else:
        require(json.loads(file.read_text()) == summary, "stale result summary")


if __name__ == "__main__":
    main()
