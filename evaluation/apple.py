#!/usr/bin/env python3
"""Validate the separate Apple Silicon controls without pairing their timings."""

import hashlib
import json
from statistics import median

from suite import HERE, PACKAGES
from verify import require, validate

ROOT = HERE / "results"


def summarize():
    rows = []
    binaries = set()
    for name in PACKAGES:
        methods = {key: [] for key in ["branchline", "hack", "workspace"]}
        for trial in range(1, 4):
            measured = ROOT / f"{name}-branchline-{trial}"
            timing = json.loads((measured / "timing.json").read_text())
            require(
                timing["host"] == "Darwin-arm64" and not timing["incremental"], "wrong measurement"
            )
            require(
                timing["plan_sha256"]
                == hashlib.sha256((HERE / "plans" / (name + ".json")).read_bytes()).hexdigest(),
                "changed plan",
            )
            binaries.add(timing["binary_sha256"])
            methods["branchline"].append(timing["cpu_seconds"])
            # Four early cargo-hack runs used incremental compilation. Keep
            # them in the archive but compare only the three matched runs.
            hack = trial if name == "itoa" else trial + 1
            paths = [ROOT / f"{name}-hack-{hack}.json", ROOT / f"{name}-workspace-{trial}.json"]
            data = validate(measured, paths, False, arms=["hack", "workspace"])
            require(not data["builds"].get("unresolved", 0), "incomplete benchmark")
            for arm, control in zip(("hack", "workspace"), data["controls"]):
                require(
                    control["same_incremental"] and control["disagreements"] == 0,
                    "unmatched control",
                )
                methods[arm].append(control["cpu_seconds"])
            if trial == 1 and name != "itoa":
                pilot = validate(measured, [ROOT / f"{name}-hack-1.json"], False)["controls"][0]
                require(
                    not pilot["same_incremental"] and pilot["disagreements"] == 0,
                    "unexpected pilot data",
                )
        rows.append(
            (name, sum(data["builds"].values()), {k: median(v) for k, v in methods.items()})
        )
    require(len(binaries) == 1, "binary drift")
    for label, group in [("compatible", PACKAGES[:3]), ("primary", PACKAGES[:3] + ["itoa"])]:
        selected = [r for r in rows if r[0] in group]
        rows.append(
            (
                label,
                sum(s[1] for s in selected),
                {k: sum(s[2][k] for s in selected) for k in methods},
            )
        )
    return rows, binaries.pop()


if __name__ == "__main__":
    rows, digest = summarize()
    print("# Apple Silicon cross-check\n")
    print(
        "The release-profile binary used the engine at [c4ccf55](https://github.com/nazeeh111/Branchline/tree/c4ccf5583f74daa4a659fe9ef541aa86b912766c). The compiler was rustc 1.100.0-nightly on macOS ARM64. The three methods ran separately on a loaded host. Treat these as a hardware cross-check. The [primary Linux trial](linux/RESULTS.md) rotated the methods together.\n"
    )
    print(
        "Every assignment matched both controls. Times are median child CPU seconds across three fresh target directories. Aggregate totals sum the medians of the individual plans. Ratios divide the control time by Branchline time for equal coverage. The compatible group covers arrayvec, bytes and once_cell-clean. Primary adds the itoa major migration. The mixed once_cell control is separate.\n"
    )
    print(
        "| Plan | Builds | Branchline | cargo-hack | Batched Cargo | vs cargo-hack | vs batched |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|")
    for label, builds, t in rows:
        a, b, c = t["branchline"], t["hack"], t["workspace"]
        print(
            f"| {label} | {builds:,} | {a:.2f} | {b:.2f} | {c:.2f} | {b / a:.2f}× | {c / a:.2f}× |"
        )
    print(
        "\nAll included runs set CARGO_INCREMENTAL=0. For cargo-hack, use trials 1–3 for itoa and 2–4 elsewhere. The four earlier cargo-hack pilots used incremental compilation. They agreed on outcomes and are excluded from timings. Recompute with `python3 evaluation/apple.py`. The local build used the pinned crate sources with an offline registry replacement. The recorded binary SHA-256 is `"
        + digest
        + "`."
    )
