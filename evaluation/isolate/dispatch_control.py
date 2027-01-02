#!/usr/bin/env python3
"""Isolate the semver method capture by renaming exactly one declaration."""

import argparse
import json
import subprocess
from pathlib import Path

from dispatch_runtime import run
from dispatch_verify import location, verify
from sources import restore, snapshot
from verify import require


def intervene(report, out, binary, driver, replay=False):
    d = json.loads((report / "semver/dispatch.json").read_bytes())
    verify(report / "semver", d)
    (event,) = d["changes"]
    site = event["site"]
    require(
        event["kind"] == "shadow"
        and event["after"]["krate"] == "semver"
        and site["method"] == "cmp_precedence",
        "expected the observed precedence switch",
    )
    tree = report / "semver/inputs"
    old, new = tree / "before", tree / "after"
    source = snapshot(new)
    path = "src/lib.rs"
    declaration = ("pub fn " + site["method"] + "(").encode()
    rename = b"pub fn branchline_control("
    original = source[path]
    require(original.count(declaration) == 1 and rename not in original, "unclear declaration")
    altered = original.replace(declaration, rename)
    require(altered.replace(rename, declaration) == original, "non-reversible intervention")
    out.mkdir(parents=True)
    alternative = out / "alternative"
    restore(alternative, {**source, path: altered})
    # Construct another candidate from the changed bytes, then undo that
    # single edit. Verify all files, including the manifest, before compiling.
    restored = out / "restored"
    restore(restored, {**snapshot(alternative), path: altered.replace(rename, declaration)})
    require(snapshot(restored) == source, "inexact reversal")
    root = out / "comparison"
    p = subprocess.run(
        [
            binary,
            "dispatch",
            old,
            new,
            alternative,
            restored,
            "--downstream",
            tree / "client-000",
            "--vary",
            "metadata",
            "--allow-build-script",
            "--driver",
            driver,
            "--out",
            root,
        ],
        timeout=1800,
        capture_output=True,
        text=True,
    )
    require(p.returncode == 1, p.stderr[-600:] + p.stdout[-600:])
    result = json.loads((root / "dispatch.json").read_bytes())
    verify(root, result, driver if replay else None)
    require(
        [c["release"] for c in result["changes"]] == [1, 3]
        and all(
            location(c["site"]) == location(site)
            and c["clients"] == event["clients"]
            and c["before"] == event["before"]
            and c["after"] == event["after"]
            for c in result["changes"]
        )
        and not result["incomplete"]
        and not result["unpaired"],
        "different intervention effect",
    )
    for i in (0, 1):
        rows = result["cells"][i::2]
        require(
            rows[0]["methods"] == rows[2]["methods"] and rows[1]["methods"] == rows[3]["methods"],
            "method selection did not reverse",
        )
        require(len({r["lock"] for r in rows[1:]}) == 1, "candidate lock changed")
    runtime = out / "runtime"
    records = run(root, result, 0, Path(__file__).with_name("compare.rs").read_bytes(), runtime)
    expected = [(report / "runtime" / f"case-{i:03d}" / "stdout").read_bytes() for i in range(4)]
    require(
        len(records) == 8
        and expected[1] != expected[3]
        and all(
            (runtime / r["folder"] / "stdout").read_bytes() == expected[i % 4]
            for i, r in enumerate(records)
        ),
        "runtime intervention failed",
    )
    require(snapshot(new) == source and snapshot(restored) == source, "mutated input")
    print(
        "Renaming the candidate method restored all 25 outputs. Reversing that single edit restored the six differences."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("history", type=Path)
    parser.add_argument("binary", type=Path)
    parser.add_argument("driver", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    intervene(
        args.history.resolve(),
        args.out.resolve(),
        args.binary.resolve(),
        args.driver.resolve(),
        args.replay,
    )
