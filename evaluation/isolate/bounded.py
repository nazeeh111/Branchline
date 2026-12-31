#!/usr/bin/env python3
"""Replay five source investigations with an eight-check cap and no projected results."""

import argparse
import json
import subprocess
from pathlib import Path

from history import ROOT, materialize
from sources import verify as verify_sources
from verify import replay, require, validate

# The last two fields are evaluation assertions. Neither the paths nor the
# declaration labels below are passed to the search.
CASES = {
    "arrayvec": ("0.7.2", "0.7.6", "E0282", "impl AsRef<Path> for ArrayString"),
    "once_cell": ("1.17.0", "1.21.3", "E0308", "impl Clone for OnceBox"),
    "bytes": ("1.4.0", "1.10.1", "E0790", "impl BufMut for &mut [core::mem::MaybeUninit"),
    "semver": ("1.0.16", "1.0.26", "E0061", "fn Version::cmp_precedence"),
    "itoa": ("0.4.8", "1.0.15", "E0382", "impl Copy for Buffer"),
}

# Locked upstream archives outside the shorter historical sample.
EXTRA = [
    dict(
        package="arrayvec",
        version="0.7.2",
        repo="bluss/arrayvec",
        tag="0.7.2",
        sha256="a4f704a74bd8365690a5f7ef114f9284d7851cf1176e85a48838a7f981dbd4b7",
    ),
    dict(
        package="once_cell",
        version="1.17.0",
        repo="matklad/once_cell",
        tag="v1.17.0",
        sha256="376ef1f49311413ff2cbdae22ddbe425a0748f1c578726d3111e6dbec4902ebb",
    ),
    dict(
        package="once_cell",
        version="1.21.3",
        repo="matklad/once_cell",
        tag="v1.21.3",
        sha256="5c7df12a42658637d0eab9cf16f315975cfdd1abc4d14524058ea5f280c27a42",
    ),
    dict(
        package="bytes",
        version="1.10.1",
        repo="tokio-rs/bytes",
        tag="v1.10.1",
        sha256="cdea880e14c4ddf54b51df5073f2cd027406500a0ff331dbe2ec236fadb007c7",
    ),
]


def pins(name, versions):
    records = json.loads((ROOT / "evaluation/corpus.lock.json").read_text()) + EXTRA
    for version in versions:
        (p,) = [r for r in records if (r["package"], r["version"]) == (name, version)]
        yield p


def inspect(data):
    d = validate(data)
    name = d["package"]
    old, new, diagnostic, expected = CASES[name]
    masked = name == "itoa"
    (p,) = d["profiles"]
    require(
        d["units"] == "items"
        and d["budget"] == 8
        and d["source_only"]
        and d["patch_requested"]
        and d["exit"] == 1
        and d["source_mode"] == "direct"
        and d["witness"]["diagnostic"]["code"] == diagnostic
        and not p["disagreement"]
        and d["allow_build_script"] == (name == "semver")
        and bool(d["caller_barrier"]) == (name == "semver"),
        "wrong evidence contract",
    )
    n = len(d["edits"])
    require(
        len(p["controls"]) == len(p["cells"]) == 3
        and p["baseline"] == "pass"
        and p["candidate"] == ("pass" if masked else "fail")
        and p["passed"] == "2"
        and p["failed"] == "1"
        and int(p["unresolved"]) == (1 << n) - 3,
        "expected exactly three ordinary observations",
    )
    (edge,) = p["switches"]
    (project,) = d["projects"]
    edit = d["edits"][edge["edit"]]
    require(
        edge["breaks"] != masked
        and edge["contexts"] == "1"
        and {edge["pass_check"], edge["fail_check"]} == {1, 2}
        and edit["declaration"].startswith(expected)
        and edit["hunk"]["before"]["count"] == 0
        and project["confirmed"]
        and project["switch"] == 0,
        "different one-declaration intervention",
    )
    if masked:
        require(
            not d["patches"] and len(d["runs"]) == 5, "a passing proposal does not need a rollback"
        )
    else:
        (patch,) = d["patches"]
        require(
            len(d["runs"]) == 8
            and patch["edits"] == [edge["edit"]]
            and patch["file"] == "rollback-1.patch"
            and not patch["reason"]
            and [d["runs"][i]["status"] for i in patch["trials"]] == ["fail", "pass", "fail"],
            "missing reversible candidate patch",
        )
    return dict(
        package=name,
        releases=[old, new],
        diagnostic=diagnostic,
        caller=d["probe"],
        declaration=edit["declaration"],
        path=edit["path"],
        line=edit["hunk"]["after"]["line"],
        edits=n,
        ordinary_checked=len(p["controls"]),
        unresolved=p["unresolved"],
        full_source=p["candidate"],
        verified_rollbacks=len(d["patches"]),
        checks=len(d["runs"]),
    )


def study(args, name):
    output = args.out.resolve()
    sources = output / "sources"
    inputs = []
    for pin in pins(name, CASES[name][:2]):
        materialize(pin, args.cache, directory=sources)
        inputs.append(sources / f"{name}-{pin['version']}")
    dest = output / name
    if args.binary:
        cmd = [
            args.binary,
            "isolate",
            *inputs,
            "--direct",
            "--items",
            "--source-only",
            "--witness",
            ROOT / f"evaluation/findings/{name}/check/witnesses/0000",
            "--patch",
            "--budget",
            "8",
            "--out",
            dest,
        ]
        if name == "semver":
            cmd.append("--allow-build-script")
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=3600)
        require(
            proc.returncode == 1,
            f"{name} returned {proc.returncode}\n{proc.stderr[-900:]}\n{proc.stdout[:800]}",
        )
    d = json.loads((dest / "report.json").read_text())
    require(d["package"] == name, "different package")
    result = inspect(d)
    replay(dest, d)
    verify_sources(dest, *inputs, True)
    print("::notice title=Bounded source isolation::" + json.dumps(result), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--binary", type=Path, help="generate fresh reports before verification")
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--case", action="append", choices=CASES)
    args = parser.parse_args()
    results = [study(args, name) for name in (args.case or CASES)]
    print(
        "Replayed",
        len(results),
        "contrasts and",
        sum(x["verified_rollbacks"] for x in results),
        "patches from",
        sum(x["checks"] for x in results),
        "recorded Cargo checks. Independent replays are additional.",
    )
