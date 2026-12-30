#!/usr/bin/env python3
"""Exercise overlapping modules, embedded files, negative lookups and witness isolation."""

import argparse
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from conditional_records import require
from conditional_records import validate as certificate
from diagnose.fixture import publish
from verify import validate


def create(root):
    records = []
    for name in [
        "baseline",
        "narrow",
        "same-change",
        "unused",
        "binary",
        "ambiguous",
        "manifest",
        "script",
    ]:
        pkg = root / name
        src = pkg / "src"
        src.mkdir(parents=True)
        (pkg / "Cargo.toml").write_text(
            '[package]\nname="split-point"\nversion="0.1.'
            + str(int(name == "manifest"))
            + '"\nedition="2021"\n[features]\nwire=[]\nblob=[]\n'
        )
        (src / "lib.rs").write_text(
            '#[cfg(feature="wire")] mod wire;\n#[cfg(feature="wire")] pub use wire::read;\n'
            '#[cfg(not(feature="wire"))] pub fn read()->u8 { 5 }\n'
            '#[cfg(feature="blob")] pub fn size()->[u8;include_bytes!("bytes.bin").len()] { *include_bytes!("bytes.bin") }\n'
            "pub fn stable()->usize { 0 }\n"
        )
        changed = name in ("narrow", "same-change")
        (src / "wire.rs").write_text("pub fn read()->" + ("u16" if changed else "u8") + " { 5 }\n")
        (src / "bytes.bin").write_bytes(b"\x81\x02" if name == "binary" else b"\x81")
        if name in ("unused", "same-change"):
            (src / "not_loaded.rs").write_text("invalid Rust that would fail if parsed")
        if name == "ambiguous":
            (src / "wire").mkdir()
            (src / "wire/mod.rs").write_text("pub fn read()->u8 { 0 }\n")
        if name == "script":
            (pkg / "build.rs").write_text("fn main() {}\n")
        records.append(dict(id=name, path=name))
    data = dict(
        schema=1,
        package="split-point",
        revisions=records,
        features=["wire", "blob", "client"],
        forward={"wire": "wire", "blob": "blob"},
        support="true",
        targets=["host"],
        default_features=False,
        probes=[
            dict(id="read", body="let _: u8 = api::read();"),
            dict(id="bytes", body="let _: [u8; 1] = api::size();", when="blob"),
            dict(id="stable", body="let _: usize = api::stable();"),
        ],
        consumers=[
            dict(id="device", probes=["read", "bytes", "stable"]),
            dict(id="monitor", probes=["stable"], support="client"),
        ],
    )
    (root / "plan.json").write_text(json.dumps(data))
    return data


def verify_reads(plan, report):
    """Use explicit, trusted checkout paths, independent of paths in report data."""
    data = json.loads(plan.read_text())
    require(data["revisions"] == report["family"]["plan"]["revisions"], "changed revision inputs")
    roots = [(plan.parent / r["path"]).resolve() for r in data["revisions"]]
    record = report["study"]["revisions"]
    for o in record["observations"]:
        group = next(g for g in record["cohorts"] if o["revision"] in g)
        a = roots[o["revision"]]
        inp = o["inputs"]
        for tail in inp["missing_library"]:
            path = Path("/rustc/b90dc1e597db0bbc0cab0eccb39747b1a9d7e607/library/") / tail
            try:
                with path.open("rb"):
                    raise ValueError("expected missing standard library source")
            except FileNotFoundError:
                pass
        paths = set(inp["text"] + inp["binary"])
        for j in group:
            b = roots[j]
            require(
                (a / "Cargo.toml").read_bytes() == (b / "Cargo.toml").read_bytes(), "manifest drift"
            )
            changed = {
                p
                for p in paths
                if not (b / p).is_file() or (a / p).read_bytes() != (b / p).read_bytes()
            }
            changed |= {p for p in inp["present"] if not (b / p).exists()}
            changed |= {p for p in inp["missing"] if (b / p).exists()}
            if not changed:
                require(j in o["valid"], "missing reusable region")
            else:
                require(
                    j not in o["valid"] and o["changed"][str(j)] in changed,
                    "incorrect invalidating read",
                )


def reject(report, mutate):
    sample = copy.deepcopy(report)
    mutate(sample["study"]["revisions"])
    try:
        certificate(sample)
    except ValueError:
        return
    raise ValueError("accepted mutated source record")


def environment(args, root):
    """The dependency must never learn a reusable pass from observer-only state."""
    plan = create(root)
    plan["revisions"] = plan["revisions"][:2]
    for i, item in enumerate(plan["revisions"]):
        lib = root / item["path"] / "src/lib.rs"
        lib.write_text(
            "pub const N:usize=if "
            + ("true" if i else "false")
            + ' && option_env!("BRANCHLINE_INPUT_LOG").is_none() {2} else {1};\n'
        )
    plan.update(
        features=[],
        forward={},
        probes=[dict(id="size", body="let _: [u8;1]=[0;api::N];")],
        consumers=[dict(id="user", probes=["size"])],
    )
    path = root / "plan.json"
    path.write_text(json.dumps(plan))
    out = root / "results"
    result = subprocess.run(
        [args.binary, "check", path, "--driver", args.driver, "--share-revisions", "--out", out],
        timeout=200,
    )
    require(result.returncode == 1, "observer changed a real regression into a pass")
    data = json.loads((out / "report.json").read_text())
    state = data["study"]["revisions"]
    require(
        data["counts"]["regressions"] == 1 and not state["observations"] and not state["reused"],
        "an environment-dependent trace was shared",
    )
    validate(out, [], True)


def optional(args, root):
    """An inactive edge is harmless. Once activated, it must block transfer."""
    home = root / "home"
    home.mkdir(parents=True)
    publish(root, "helper", code="pub const VALUE: u8 = 7;\n")
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="test"\n[source.test]\ndirectory='
        + json.dumps(str(root / "registry"))
        + "\n"
    )
    versions = ["first", "second"]
    for i, name in enumerate(versions):
        folder = root / name
        (folder / "src").mkdir(parents=True)
        (folder / "Cargo.toml").write_text(
            '[package]\nname="consumer-api"\nversion="0.1.0"\nedition="2021"\n'
            '[dependencies]\nhelper={version="1",optional=true}\n'
        )
        (folder / "src/lib.rs").write_text(
            '#[cfg(feature="helper")] mod active;\n#[cfg(feature="helper")] pub use active::read;\n'
            '#[cfg(not(feature="helper"))] pub fn read()->u8 { 8 }\n'
        )
        (folder / "src/active.rs").write_text(
            "pub fn read()->" + ("u16" if i else "u8") + " { helper::VALUE.into() }\n"
        )
    plan = root / "plan.json"
    plan.write_text(
        json.dumps(
            dict(
                schema=1,
                package="consumer-api",
                revisions=[dict(id=n, path=n) for n in versions],
                features=["on"],
                forward={"helper": "on"},
                default_features=False,
                probes=[dict(id="read", body="let _: u8 = api::read();")],
                consumers=[dict(id="reader", probes=["read"])],
            )
        )
    )
    out = root / "result"
    proc = subprocess.run(
        [
            args.binary,
            "check",
            plan,
            "--out",
            out,
            "--driver",
            args.driver,
            "--share-revisions",
            "--audit",
        ],
        env=dict(os.environ, CARGO_HOME=str(home)),
        timeout=180,
    )
    require(proc.returncode == 1, "failed to expose active dependency")
    report = json.loads((out / "report.json").read_text())
    rec = report["study"]["revisions"]
    print("optional edges", rec, report["counts"])
    require(rec["cohorts"] == [[0, 1]] and rec["reused"] == 1, "dormant optional edge")
    require(
        len(rec["observations"]) == 1 and rec["observations"][0]["mask"] == 0,
        "promoted dependency-active result",
    )
    require(
        report["counts"]["regressions"] == 1
        and not report["study"]["disagreements"]
        and len(report["study"]["audit"]) == 4,
        "active fallback missed regression",
    )
    verify_reads(plan, report)
    validate(out, [], False)


def check(args, root):
    plan = create(root)
    output = root / "combined"
    cmd = [
        args.binary,
        "check",
        root / "plan.json",
        "--out",
        output,
        "--driver",
        args.driver,
        "--share-revisions",
        "--audit",
    ]
    proc = subprocess.run(cmd, timeout=1000)
    require(proc.returncode == 1, "expected the changed methods and embedded data to break clients")
    report = json.loads((output / "report.json").read_text())
    stats = report["counts"]
    state = report["study"]
    rec = state["revisions"]
    print(
        "revision guards",
        rec["cohorts"],
        rec["excluded"],
        rec["reused"],
        len(rec["observations"]),
        stats,
    )
    require(
        rec["cohorts"] == [list(range(6))] and set(rec["excluded"]) == {"6", "7"},
        "unexpected source eligibility",
    )
    require(rec["reused"] > 0 and len(rec["observations"]) >= 4, "no observed queries were shared")
    require(
        len(state["audit"]) == 96 and not state["skipped_audits"] and not state["disagreements"],
        "audit failed",
    )
    require(stats["regressions"] == 12 and stats["unknown_builds"] == 6, "incorrect support")
    verify_reads(root / "plan.json", report)
    inputs = rec["observations"]
    require(
        any(o["revision"] == 0 and o["changed"].get("5") == "src/wire/mod.rs" for o in inputs),
        "negative lookup not enforced",
    )
    require(
        any(o["revision"] == 0 and o["changed"].get("4") == "src/bytes.bin" for o in inputs),
        "binary input not enforced",
    )
    require(
        any(o["revision"] == 0 and 1 in o["valid"] for o in inputs),
        "inactive file defeated sharing",
    )
    require(
        any(o["revision"] == 1 and 2 in o["valid"] for o in inputs),
        "no individual query survived in a failing family",
    )
    require(all(o["revision"] != 3 for o in inputs), "unused module compiled")
    validate(output, [], True)
    reject(report, lambda r: r.update(reused=r["reused"] + 1))
    reject(report, lambda r: r["observations"][0]["inputs"]["text"].remove("src/lib.rs"))
    reject(report, lambda r: r["observations"][0]["valid"].remove(0))
    reject(report, lambda r: r["observations"][0]["valid"].append(7))
    # Check ordinary fresh comparison, unrelated to the compiler's cache.
    plain = root / "ordinary"
    direct = subprocess.run(
        [args.binary, "check", root / "plan.json", "--direct", "--out", plain], timeout=1000
    )
    require(direct.returncode == 1, "ordinary verdict changed")
    other = json.loads((plain / "report.json").read_text())
    validate(plain, [], False)

    def holds(nodes, label, m):
        while label >= 2:
            n = nodes[label - 2]
            label = n["on" if m & 1 << n["var"] else "off"]
        return label == 1

    def vector(d):
        nodes = d["family"]["decision_nodes"]
        return [
            [
                next((s for s in ("passed", "failed", "unresolved") if holds(nodes, w[s], m)), None)
                for m in range(1 << len(plan["features"]))
            ]
            for w in d["study"]["worlds"]
        ]

    require(vector(report) == vector(other), "different answer from independent Cargo run")
    print(
        "::notice title=Guarded revision validation::"
        + json.dumps(dict(reuses=rec["reused"], observations=len(inputs), **stats))
    )
    args.out.mkdir(parents=True)
    for name in ("report.json", "summary.md"):
        shutil.copyfile(output / name, args.out / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("driver", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="revision observations ") as t:
        check(args, Path(t).resolve())
        optional(args, Path(t).resolve() / "optional")
        environment(args, Path(t).resolve() / "environment")
