#!/usr/bin/env python3
"""Reconstruct each exchange and recompute CPU rates from frozen evidence."""

import argparse
import hashlib
import json
import lzma
import math
import re
import statistics
import tomllib
from pathlib import Path

from benchmark import ARMS, PIN, PROBES, verify
from verify import require

SNAPSHOT = "0aee4698de1b170b66a9b8499d3b98e010528c11"
ROOT = Path(__file__).resolve().parent / "results" / SNAPSHOT[:7]
FILES = (
    "aarch64/memchr.rs",
    "aarch64/mod.rs",
    "aarch64/neon/mod.rs",
    "wasm32/memchr.rs",
    "wasm32/mod.rs",
    "wasm32/simd128/mod.rs",
    "x86_64/avx2/mod.rs",
    "x86_64/memchr.rs",
    "x86_64/mod.rs",
    "x86_64/sse2/mod.rs",
)
SOURCES = ["src/arch/" + k for k in FILES]


def decoded(bits):
    # Report position 0 corresponds to the least significant Cargo mask bit.
    return sum((s == "1") << i for i, s in enumerate(bits))


def observation(raw):
    require(
        not any(t in raw for t in (b"/Users/", b"/var/folders/", b"/home/", b"/private/")),
        "nonportable path",
    )
    record = json.loads(raw)
    desc = record["study"]
    host, case = desc["host"], desc["case"]
    require(
        desc["git"] == SNAPSHOT
        and desc["rounds"] == 3
        and desc["package"] == PIN
        and desc["probe"] == PROBES[case]
        and desc["paths"] == SOURCES
        and host in ("aarch64-apple-darwin", "x86_64-unknown-linux-gnu")
        and all(f"host: {host}" in desc[k].splitlines() for k in ("rustc", "cargo")),
        "different study or host",
    )
    summary = verify(record)
    relevant = [i for i, name in enumerate(FILES) if name.startswith(host.split("-")[0] + "/")]
    bits = sum(1 << i for i in relevant)
    expected = {m: case == "plain" or m & bits == 0 for m in range(1024)}
    material = {}
    cpu = {arm: [] for arm in ARMS}
    for i, trial in enumerate(record["trials"]):
        group, slot = divmod(i, 3)
        arm = ARMS[(slot + group) % 3]
        row = trial["timing"]
        data = trial["data"]
        require(
            row["name"] == f"{group + 1}-{arm}"
            and row["code"] == int(case == "inference" and arm == "branchline"),
            "rotation or exit code",
        )
        require(
            all(
                type(row[k]) in (float, int) and math.isfinite(row[k]) and row[k] > 0
                for k in ("cpu", "wall")
            ),
            "invalid clock",
        )
        cpu[arm].append(row["cpu"])
        if arm == "branchline":
            (profile,) = data["profiles"]
            require(
                profile["features"] == []
                and data["defaults"]
                and data["rustc"].strip() == desc["rustc"].strip(),
                "different Rust invocation",
            )
            lock = profile["lock"]
            results = {}
            for c in profile["cells"]:
                mask = decoded(c["guard"])
                require(mask not in results and mask & ~bits == 0, "duplicated projected state")
                ref = data["runs"][c["run"]]
                require(
                    ref["role"] == "isolate-control"
                    and ref["status"] == c["status"]
                    and ref["status"] in ("pass", "fail"),
                    "missing reference",
                )
                require(ref["resolved"] == ["alloc", "default", "std"], "feature set")
                results[mask] = (
                    ref["status"] == "pass",
                    sorted(
                        {(d["code"], d["message"]) for d in ref["diagnostics"] if d["query"] == 0}
                    ),
                )
            require(len(results) == 1 << len(relevant), "missing projected state")
            table = {k: results[k & bits] for k in expected}
        else:
            lock = data["lock"]
            sequence = (
                relevant
                if arm == "oracle"
                else [j for j in range(10) if j not in relevant] + relevant
            )
            results = {}
            previous = 0
            for pos, e in enumerate(data["steps"]):
                gray = pos ^ (pos >> 1)
                mask = sum(((gray >> k) & 1) << v for k, v in enumerate(sequence))
                require(
                    e["mask"] == mask and e["resolved"] == ["alloc", "default", "std"],
                    "different Cargo order or resolution",
                )
                require(
                    e["fresh"] == (pos > 0 and ((mask ^ previous) & bits) == 0),
                    "different dependency freshness",
                )
                require((type(e["client_fresh"]) is bool) == e["passed"], "missing caller evidence")
                previous = mask
                results[mask] = (e["passed"], sorted({tuple(error) for error in e["errors"]}))
            table = {k: results[k & bits if arm == "oracle" else k] for k in expected}
        packages = tomllib.loads(lock)["package"]
        require(
            {(p["name"], p["version"]) for p in packages}
            == {("memchr", "2.7.5"), ("branchline_subject", "0.0.0")}
            and len(packages) == 2,
            "dependency lock",
        )
        require({m: r[0] for m, r in table.items()} == expected, "incorrect source choices")
        if not material:
            material = table
        require(table == material, "different verdict or primary error")
    require({a: sum(t) for a, t in cpu.items()} == summary["cpu"], "incorrect timing sums")
    summary["per_rotation"] = [
        round(x / y, 3) for x, y in zip(cpu["incremental"], cpu["branchline"], strict=True)
    ]
    summary["median_ratio"] = round(
        statistics.median(cpu["incremental"]) / statistics.median(cpu["branchline"]), 3
    )
    return summary


def check(path):
    raw = path.read_bytes()
    summary = observation(lzma.decompress(raw))
    require(
        path.name == f"{summary['architecture']}-{summary['case']}.json.xz", "mislabelled evidence"
    )
    return summary, hashlib.sha256(raw).hexdigest()


def check_jobs(path):
    """Tie the hosted job summaries to all nine per-selection trials per caller."""
    receipt = json.loads(path.read_text())
    require(
        receipt["sha"] == SNAPSHOT and receipt["workflow"] == 52933678814,
        "wrong workflow or source",
    )
    jobs = receipt["jobs"]
    require([r["job"] for r in jobs] == [163882432527, 163882432844], "missing hosted run")
    for record, case in zip(jobs, ("plain", "inference"), strict=True):
        rows = record["measurements"]
        archive = path.parent / f"x86_64-unknown-linux-gnu-{case}.json.xz"
        raw = lzma.decompress(archive.read_bytes())
        measured = observation(raw)
        require(
            all(measured[key] == v for key, v in record["summary"].items()),
            "job and artifact summaries differ",
        )
        actual = [t["timing"] for t in json.loads(raw)["trials"]]
        require(
            len(actual) == len(rows)
            and all(
                all(a[k] == r[k] for k in ("name", "cpu", "wall", "code"))
                for a, r in zip(actual, rows, strict=True)
            ),
            "job and artifact rotations differ",
        )
        totals = dict.fromkeys(ARMS, 0.0)
        require(
            len(rows) == 9 and re.fullmatch(r"sha256:[0-9a-f]{64}", record["zip_digest"]),
            "incomplete job",
        )
        for i, row in enumerate(rows):
            rep, slot = divmod(i, 3)
            arm = ARMS[(rep + slot) % 3]
            require(
                row["name"] == f"{rep + 1}-{arm}"
                and row["code"] == int(case == "inference" and arm == "branchline")
                and 0 < row["cpu"] < 100000
                and 0 < row["wall"] < 100000,
                "wrong host rotation",
            )
            totals[arm] += row["cpu"]
        require(
            record["summary"]
            == dict(
                architecture="x86_64-unknown-linux-gnu",
                case=case,
                requests=1024,
                passes=1024 if case == "plain" else 64,
                classes=16,
                rounds=3,
                cpu=totals,
                ratio={a: round(totals[a] / totals["branchline"], 3) for a in ARMS[:-1]},
                rate={a: round(3 * 1024 * 3600 / totals[a], 1) for a in ARMS},
            ),
            "changed hosted totals",
        )
        print(f"Linux {case} job {record['job']} confirmed CPU totals", record["summary"]["ratio"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths", nargs="*", type=Path, help="specific records for validation before archival"
    )
    args = parser.parse_args()
    if args.paths:
        paths = args.paths
    else:
        sums = {}
        for line in (ROOT / "SHA256SUMS").read_text().splitlines():
            key, name = line.split("  ")
            require(re.fullmatch("[0-9a-f]{64}", key) and name not in sums, "invalid inventory")
            sums[name] = key
        log = ROOT / "linux-jobs.json"
        require(
            hashlib.sha256(log.read_bytes()).hexdigest() == sums.pop(log.name, None),
            "workflow log digest",
        )
        check_jobs(log)
        paths = sorted(ROOT.glob("*.json.xz"))
        require(
            set(sums)
            == {p.name for p in paths}
            == {
                f"{host}-{case}.json.xz"
                for host in ("aarch64-apple-darwin", "x86_64-unknown-linux-gnu")
                for case in ("inference", "plain")
            },
            "missing or additional files",
        )
    for path in paths:
        result, digest = check(path)
        if not args.paths:
            require(digest == sums[path.name], "digest mismatch")
        print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
