#!/usr/bin/env python3
"""Run automatic release preflight on five archived comparisons, with no supplied callers."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from verify import ROOT, require

from preflight import verify

sys.path.insert(0, str(ROOT / "evaluation"))
from fetch import materialize

CASES = {
    "arrayvec": (
        "0.7.4",
        "0.7.6",
        ["api::ArrayString", "api::ArrayString::as_ptr", "api::IntoIter::as_slice"],
        3,
    ),
    "bytes": ("1.4.0", "1.5.0", ["api::BufMut", "api::buf::BufMut"], 1),
    "once_cell": (
        "1.20.2",
        "1.21.0",
        ["api::race::OnceBox", "api::race::OnceNonZeroUsize::get_unchecked"],
        2,
    ),
    "semver": ("1.0.16", "1.0.26", ["api::Version::cmp_precedence"], 1),
    "byteorder": ("1.4.3", "1.5.0", [], 0),
}
EXTRA = {
    "1.4.3": "b8e06c3fc23edb088aa6a09c193bfa137175e0fada7846efda38480e5031de1f",
    "1.5.0": "3364d63bf5d07a546e432241c1fbf53634d034690032365ef5951531e3758183",
}


def study(args, name):
    old, new, symbols, edits = CASES[name]
    pins = json.loads((ROOT / "evaluation/corpus.lock.json").read_text())
    paths = []
    for version in (old, new):
        if name == "byteorder":
            record = dict(
                package=name,
                repo="BurntSushi/byteorder",
                tag=version,
                version=version,
                sha256=EXTRA[version],
            )
        else:
            (record,) = [p for p in pins if p["package"] == name and p["version"] == version]
        materialize(record, args.cache, directory=args.out / "sources")
        paths.append(args.out / "sources" / f"{name}-{version}")
    path = args.out / name
    flags = ["--allow-build-script"] if name == "semver" else []
    if not args.rustdoc:
        flags.append("--syntax")
    process = subprocess.run(
        [args.binary, "preflight", *paths, *flags, "--out", path], timeout=10800
    )
    require(process.returncode == (1 if edits else 3), f"{name} status")
    d = verify(path, compile_projects=True)
    require(
        d["method"] == ("rustdoc" if args.rustdoc else "syntax")
        and not d["supplied"]
        and d["automatic"],
        "unexpected source of callers",
    )
    rows = d["comparisons"]
    found = sorted(r["origin"]["symbol"] for r in rows if r["regressed"])
    gate = d.get("combined") or {}
    require(not d["unresolved"] and not d["discovery"]["partial"], "unexpected comparison gaps")
    if edits:
        require(
            len(found) == len(symbols)
            and len(gate["edits"]) == edits
            and gate["file"] == "combined.patch",
            "changed historical outcome",
        )
        if not args.rustdoc:
            require(found == sorted(symbols), f"{name} reported different source hazards")
    else:
        require(
            not rows and not gate.get("file"), "absence of proposals requires an incomplete result"
        )
    return dict(
        package=name,
        before=old,
        after=new,
        method=d["method"],
        exit=d["exit"],
        requests=len(rows),
        regressed=d["regressions"],
        diagnostics=[t["diagnostic"]["code"] for t in d["traces"]],
        symbols=found,
        edits=gate.get("edits", []),
        protected=len(gate.get("goals", [])),
        checks=d["checks"] + sum(t["checks"] for t in d["traces"]) + len(gate.get("runs", [])),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument(
        "--rustdoc", action="store_true", help="require nightly and inspect expanded APIs"
    )
    p.add_argument("--only", choices=sorted(CASES))
    args = p.parse_args()
    args.binary = args.binary.resolve(strict=True)
    args.out = args.out.resolve()
    args.out.mkdir(parents=True)
    (args.out / "sources").mkdir()
    results = [study(args, k) for k in CASES if not args.only or args.only == k]
    receipt = {
        "rustc": subprocess.check_output(["rustc", "-vV"], text=True).strip(),
        "cargo": subprocess.check_output(["cargo", "-V"], text=True).strip(),
        "cases": results,
    }
    (args.out / "results.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2), flush=True)
