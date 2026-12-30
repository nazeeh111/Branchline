#!/usr/bin/env python3
"""Compare file-choice inference with incremental Cargo and prior grouping.

One edit is an additional, disjoint Borrow impl in one architecture module
in a published library. None of the changes is attributed to its authors.
"""

import argparse
import itertools
import json
import lzma
import os
import resource
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from verify import ROOT, contains, require, validate

sys.path.insert(0, str(ROOT / "evaluation"))
from fetch import materialize, tree

PIN = dict(
    package="memchr",
    version="2.7.5",
    tag="2.7.5",
    repo="BurntSushi/memchr",
    sha256="c433f1f016304addcb3c0af8f427ba1bfdef09d4041a0693e8155b7308a6ab9e",
)
ARMS = ["incremental", "oracle", "branchline"]
PROBES = {
    "plain": 'let _ = api::memchr(42,b"text");',
    "inference": 'let h = api::memmem::Finder::new(b"x"); let _ = core::borrow::Borrow::borrow(&h);',
}
ARCHES = ["aarch64", "wasm32", "x86_64"]


def edit(i):
    return (
        "\n// Branchline controlled addition in the defining crate.\n"
        f"impl core::borrow::Borrow<[u8; {i}]> for crate::memmem::Finder<'_> {{\n"
        f"    fn borrow(&self) -> &[u8; {i}] {{ &[0; {i}] }}\n"
        "}\n"
    ).encode()


def prepare(root, cache, small):
    materialize(PIN, cache, directory=root / "archive")
    base = root / "memchr-2.7.5"
    source = root / "archive" / base.name
    # Match the author's declared package excludes. All arms receive
    # exactly the same manifest and production sources, including cfgs.
    omitted = tomllib.loads((source / "Cargo.toml").read_text())["package"]["exclude"]
    require(omitted == ["/.github", "/benchmarks", "/fuzz", "/scripts", "/tmp"], "package scope")
    shutil.copytree(
        source,
        base,
        ignore=lambda path, names: {s[1:] for s in omitted} if Path(path) == source else set(),
    )
    require(tree(base / "src") == tree(source / "src"), "source drift")
    proposal = root / "proposal"
    shutil.copytree(base, proposal)
    changes = []
    for arch in ARCHES:
        directory = base / "src/arch" / arch
        changes.extend(directory.rglob("mod.rs"))
        if not small:
            changes.append(directory / "memchr.rs")
    paths = [p.relative_to(base).as_posix() for p in sorted(changes)]
    require(len(paths) == (7 if small else 10), "unexpected proposal count")
    for i, name in enumerate(paths, 1):
        with (proposal / name).open("ab") as out:
            out.write(edit(i))
    return base, proposal, paths


def save(path, data):
    path.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n")


def manifest(target, content):
    (target / "src").mkdir(parents=True)
    (target / "Cargo.toml").write_text(
        '[workspace]\n[package]\nname="branchline_subject"\nversion="0.0.0"\nedition="2021"\npublish=false\n'
        '[lib]\npath="src/lib.rs"\n[dependencies]\napi={package="memchr",path="../api",default-features=true,features=[]}\n'
    )
    (target / "src/lib.rs").write_text("pub fn __bl_q0() {\n" + content + "\n}\n")


def cargo_arm(root, trial, desc, oracle):
    """The oracle is given exact active files up front and pays no discovery cost."""
    base = root / "memchr-2.7.5"
    proposal = root / "proposal"
    host = desc["host"]
    paths = desc["paths"]
    client = trial / "client"
    work = trial / "api"
    shutil.copytree(base, work)
    manifest(client, desc["probe"])
    active = desc["active"]
    # Optimal change order for this architecture. All inactive dimensions
    # flip fastest. Adjacent Gray-code visits write exactly one source file.
    scheduled = [i for i in range(len(paths)) if i not in active] if not oracle else []
    scheduled.extend(active)
    cmd = [
        "cargo",
        "--config",
        "resolver.lockfile-path=" + json.dumps(str(client / "Cargo.lock")),
        "check",
        "--lib",
        "--offline",
        "--message-format=json",
        "--no-default-features",
        "--target",
        host,
    ]
    env = dict(
        os.environ,
        CARGO_TARGET_DIR=str(trial / "target"),
        CARGO_BUILD_BUILD_DIR=str(trial / "target"),
    )
    previous = 0
    records = []
    lock = None
    for j in range(1 << len(scheduled)):
        current = j ^ (j >> 1)
        if j:
            bit = current ^ previous
            require(bit.bit_count() == 1, "Gray step")
            name = paths[scheduled[bit.bit_length() - 1]]
            changed = (proposal if current & bit else base) / name
            # Deliberately do not preserve donor mtimes.
            shutil.copyfile(changed, work / name)
        mask = sum(1 << idx for k, idx in enumerate(scheduled) if current & (1 << k))
        proc = subprocess.run(
            cmd + (["--locked"] if j else []),
            env=env,
            cwd=client,
            capture_output=True,
            text=True,
            timeout=300,
        )
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        require(
            events and events[-1]["reason"] == "build-finished" and proc.returncode in (0, 101),
            proc.stderr[-580:],
        )
        artifacts = [e for e in events if e["reason"] == "compiler-artifact"]
        (dependency,) = [e for e in artifacts if Path(e["manifest_path"]).parent == work]
        subject = [e for e in artifacts if Path(e["manifest_path"]).parent == client]
        errors = []
        for e in events:
            if e["reason"] != "compiler-message" or e["message"]["level"] != "error":
                continue
            m = e["message"]
            require(
                Path(e["manifest_path"]).parent == client
                and any(s["is_primary"] and s["file_name"] == "src/lib.rs" for s in m["spans"]),
                "other failure",
            )
            errors.append([m["code"]["code"], m["message"]])
        success = proc.returncode == 0
        require(
            events[-1]["success"] == success
            and (bool(subject) and not errors if success else bool(errors)),
            "inconsistent cargo result",
        )
        if lock is None:
            lock = (client / "Cargo.lock").read_text()
        require((client / "Cargo.lock").read_text() == lock, "lock changed")
        records.append(
            dict(
                mask=mask,
                fresh=dependency["fresh"],
                resolved=sorted(dependency["features"]),
                passed=success,
                errors=errors,
                client_fresh=subject[0]["fresh"] if subject else None,
            )
        )
        previous = current
        if j and j % 128 == 0:
            print(trial.name, j + 1, "Cargo checks", flush=True)
    save(trial / "events.json", dict(steps=records, lock=lock))


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(root, desc, rep, arm, binary):
    name = f"{rep}-{arm}"
    trial = root / name
    trial.mkdir()
    if arm == "branchline":
        cmd = [
            binary,
            "isolate",
            root / "memchr-2.7.5",
            root / "proposal",
            "--probe",
            desc["probe"],
            "--no-projects",
            "--out",
            trial / "report",
            "--budget",
            "4096",
        ]
    else:
        cmd = [sys.executable, "-B", Path(__file__).resolve(), root, "--arm", name]
    # Only a single child runs at a time. The measurement charges the entire
    # program, report writes and every descendant including rustc.
    started = cpu()
    wall = time.monotonic()
    code = subprocess.run(cmd, timeout=10_800).returncode
    elapsed = time.monotonic() - wall
    seconds = cpu() - started
    expect = int(arm == "branchline" and desc["case"] == "inference")
    require(code == expect, f"unexpected return {code} for {name}")
    path = trial / ("report/report.json" if arm == "branchline" else "events.json")
    evidence = json.loads(path.read_text())
    timing = dict(name=name, cpu=seconds, wall=elapsed, code=code)
    save(trial / "timing.json", timing)
    print("::notice title=Measurement::" + json.dumps(timing), flush=True)
    return dict(timing=timing, data=evidence)


def check_arm(desc, arm, data):
    n = len(desc["paths"])
    active = sum(1 << i for i in desc["active"])
    require(active and active < (1 << n) - 1, "no split")
    if arm == "branchline":
        validate(data)
        (p,) = data["profiles"]
        require(
            [e["path"] for e in data["edits"]] == desc["paths"]
            and data["probe"] == desc["probe"]
            and p["actual_target"] == desc["host"]
            and p["unresolved"] == "0"
            and not p["disagreement"],
            "incorrect scope",
        )
        require(
            data["source_mode"] == "dep-info" and len(p["cells"]) == 1 << active.bit_count(),
            "incorrect grouping",
        )
        require(
            all(
                all((c["guard"][i] != "*") == (i in desc["active"]) for i in range(n))
                for c in p["cells"]
            ),
            "different source visibility",
        )
        statuses = []
        for mask in range(1 << n):
            selected = {i for i in range(n) if mask & (1 << i)}
            (c,) = [c for c in p["cells"] if contains(c["guard"], selected)]
            statuses.append(c["status"] == "pass")
        return statuses, p["resolved"], p["lock"]
    records = data["steps"]
    expected = 1 << (len(desc["active"]) if arm == "oracle" else n)
    require(
        len(records) == expected and len({r["mask"] for r in records}) == expected,
        "missing Cargo selections",
    )
    previous = None
    for r in records:
        require(
            r["resolved"] == records[0]["resolved"]
            and (r["errors"] == [] if r["passed"] else {a[0] for a in r["errors"]} == {"E0283"}),
            "different Cargo diagnostic",
        )
        if previous is None or (previous ^ r["mask"]) & active:
            require(not r["fresh"], "Cargo returned old metadata after an active edit")
        if previous is not None:
            require((previous ^ r["mask"]).bit_count() == 1, "missed Gray-code transition")
        previous = r["mask"]
    table = {r["mask"]: r["passed"] for r in records}
    return (
        [table[i & active if arm == "oracle" else i] for i in range(1 << n)],
        records[0]["resolved"],
        data["lock"],
    )


def verify(record):
    desc = record["study"]
    n = len(desc["paths"])
    require(
        desc["package"] == PIN and desc["probe"] == PROBES[desc["case"]] and n in (7, 10),
        "changed inputs",
    )
    require(
        desc["active"]
        == [
            i
            for i, name in enumerate(desc["paths"])
            if name.startswith("src/arch/" + desc["host"].split("-")[0] + "/")
        ],
        "bad active oracle",
    )
    rounds = desc["rounds"]
    require(rounds in (1, 3) and len(record["trials"]) == rounds * 3, "missing trial")
    reference = None
    times = dict.fromkeys(ARMS, 0.0)
    for i, trial in enumerate(record["trials"]):
        rep, order = divmod(i, 3)
        arm = ARMS[(rep + order) % 3]
        t = trial["timing"]
        require(
            t["name"] == f"{rep + 1}-{arm}" and 0 < t["cpu"] < 100000 and 0 < t["wall"] < 100000,
            "invalid timing",
        )
        result = check_arm(desc, arm, trial["data"])
        if reference is None:
            reference = result
        require(reference == result, "different outcomes, lock or active features")
        times[arm] += t["cpu"]
    active = sum(1 << i for i in desc["active"])
    require(
        reference[0] == [not (desc["case"] == "inference" and i & active) for i in range(1 << n)],
        "unexpected real compiler verdict",
    )
    builds = 1 << n
    return dict(
        architecture=desc["host"],
        case=desc["case"],
        requests=builds,
        passes=sum(reference[0]),
        classes=1 << len(desc["active"]),
        rounds=rounds,
        cpu=times,
        rate={arm: round(builds * rounds * 3600 / v, 1) for arm, v in times.items()},
        ratio={arm: round(times[arm] / times["branchline"], 3) for arm in ARMS[:-1]},
    )


def start(args):
    root = args.out.resolve()
    root.mkdir(parents=True)
    base, proposal, paths = prepare(root, args.cache, args.small)

    def tool(name):
        return subprocess.check_output([name, "-Vv"], text=True).strip()

    rustc = tool("rustc")
    (host,) = [line[6:] for line in rustc.splitlines() if line.startswith("host: ")]
    arch = host.split("-")[0]
    require(arch in {"x86_64", "aarch64"}, "benchmark requires native x86_64 or aarch64")
    active = [i for i, name in enumerate(paths) if name.startswith("src/arch/" + arch + "/")]
    rounds = 1 if args.quick else 3
    desc = dict(
        case=args.case,
        package=PIN,
        paths=paths,
        active=active,
        host=host,
        rustc=rustc,
        cargo=tool("cargo"),
        probe=PROBES[args.case],
        rounds=rounds,
        git=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    )
    save(root / "study.json", desc)
    original = [tree(base), tree(proposal)]
    if args.preview:
        result = measure(root, desc, 1, "branchline", args.binary.resolve())
        print("passed", sum(check_arm(desc, "branchline", result["data"])[0]))
        return
    trials = []
    for rep in range(rounds):
        for arm in ARMS[rep:] + ARMS[:rep]:
            trials.append(measure(root, desc, rep + 1, arm, args.binary.resolve()))
            require([tree(base), tree(proposal)] == original, "input drift")
            check_arm(desc, arm, trials[-1]["data"])
    record = dict(study=desc, trials=trials)
    summary = verify(record)
    with lzma.open(root / "measurements.json.xz", "xt") as stream:
        json.dump(record, stream, sort_keys=True, separators=(",", ":"))
    print("::notice title=Complete study::" + json.dumps(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--case", choices=PROBES, default="inference")
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--small", action="store_true")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument(
        "--arm",
        choices=[f"{r}-{a}" for r, a in itertools.product(range(1, 4), ARMS[:-1])],
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()
    if args.arm:
        cargo_arm(
            args.out,
            args.out / args.arm,
            json.loads((args.out / "study.json").read_text()),
            args.arm.endswith("oracle"),
        )
    elif args.binary:
        for var in (
            "RUSTFLAGS",
            "CARGO_BUILD_TARGET",
            "CARGO_RESOLVER_LOCKFILE_PATH",
            "CARGO_TARGET_DIR",
            "CARGO_BUILD_BUILD_DIR",
        ):
            os.environ.pop(var, None)
        os.environ.update(
            CARGO_INCREMENTAL="1",
            CARGO_NET_OFFLINE="true",
            CARGO_BUILD_JOBS="2",
            CARGO_ENCODED_RUSTFLAGS="",
            RUSTC_WRAPPER="",
            RUSTC_WORKSPACE_WRAPPER="",
            CARGO_PROFILE_DEV_DEBUG="0",
        )
        start(args)
    else:
        with lzma.open(args.out, "rt") as stream:
            print(json.dumps(verify(json.load(stream)), indent=2))
