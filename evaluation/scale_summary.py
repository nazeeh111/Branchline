#!/usr/bin/env python3
"""Recompute the published scaling table from the individual timing records."""

import hashlib
import math
import re

from sweep import (
    ARMS,
    COMPATIBLE,
    CONTROLS,
    HERE,
    PACKAGES,
    SPEC,
    digest,
    extend,
    markdown,
    read,
    rotate,
    summarize,
)
from verify import require


def recompute(tree):
    d = read(tree / "summary.json")
    require(
        d["spec"] == digest(HERE / "scaling.json")
        and d["trials"] == SPEC["trials"] == 3
        and d["profile"] == "full",
        "different scaling protocol",
    )
    plans = {}
    for name in PACKAGES:
        path = HERE / "plans" / (name + ".json")
        plans["fixed-" + name] = (digest(path), len(read(path)["features"]))
    for width in SPEC["widths"]:
        for case in COMPATIBLE:
            name = f"{case}-{width}"
            body = extend(case, width, tree / "plans" / (name + ".json"))
            plans[name] = (hashlib.sha256(body.encode()).hexdigest(), width)
    for r in d["rows"]:
        key = r["case"]
        sha, width = plans[key]
        require(
            r["inputs"] == sha
            and r["builds"] == 2 << width
            and r["order"] == rotate(ARMS, list(plans).index(key) + r["trial"] - 1)
            and r["builds"] == 2 * sum(r["comparisons"].values())
            and set(r["comparisons"]) <= {"regressed", "retained", "still_failing", "repaired"}
            and r["host"] == "Linux-x86_64"
            and r["rustc"].startswith("rustc 1.94.0 ")
            and r["cargo"].startswith("cargo 1.94.0 ")
            and set(r["controls"]) == set(CONTROLS)
            and all(
                re.fullmatch("[0-9a-f]{64}", h)
                for h in [r["binary"], r["report"], *r["controls"].values()]
            )
            and all(math.isfinite(r[m][k]) and r[m][k] > 0 for k in ARMS for m in ("cpu", "wall")),
            "input, environment, schedule or measurement drift",
        )
    require(
        len(d["rows"]) == 51
        and sum(r["builds"] for r in d["rows"]) == 30624
        and d["groups"] == summarize(d["rows"], 3, list(plans))
        and markdown(d["groups"], 3) == (tree / "RESULTS.md").read_text(),
        "incorrect scaling aggregate",
    )
    print("Recomputed 51 paired timing records and 23 scaling rows from", tree.name)
    return d


def check():
    recompute(HERE / "results/scaling")
    for version in ("03", "04"):
        verify_release(version)


def verify_release(version):
    directory = HERE / ("results/scaling-" + version)
    release = HERE.parent / ("releases/v0." + version[1:] + ".0")
    manifest = read(release / "studies.json")["studies"]["sweep"]
    require(
        digest(directory / "summary.json") == manifest["summary_sha256"],
        f"measurement drift in {release.name}",
    )
    latest = recompute(directory)
    published = read(release / "throughput.json")
    require(
        set(published) == {"compatible", "primary", "width-4", "width-6", "width-8", "width-10"}
        and all(latest["groups"][name] == result for name, result in published.items()),
        "reported rates changed",
    )


if __name__ == "__main__":
    check()
