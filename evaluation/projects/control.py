"""Record independent stock Cargo and cargo-hack controls without a Branchline library."""

import json
import os
import re
import resource
import shlex
import subprocess
import time
import tomllib
from pathlib import Path

from inputs import dependencies, key, members, require
from replay import host


def features(case, mask):
    return sorted(name for i, name in enumerate(case["flags"]) if mask & (1 << i))


def flags(case, mask):
    values = features(case, mask)
    return ["--no-default-features"] + (["--features", ",".join(values)] if values else [])


def invoke(root, args, target, expected=(0,)):
    env = dict(os.environ, CARGO_TARGET_DIR=str(target))
    start = time.monotonic()
    a = resource.getrusage(resource.RUSAGE_CHILDREN)
    p = subprocess.run(args, env=env, cwd=root, capture_output=True, text=True)
    b = resource.getrusage(resource.RUSAGE_CHILDREN)
    cost = dict(
        wall=time.monotonic() - start, cpu=(b.ru_utime - a.ru_utime) + (b.ru_stime - a.ru_stime)
    )
    require(
        p.returncode in expected,
        f"{args[0]} exited {p.returncode} {p.stderr[-700:]} {p.stdout[-250:]}",
    )
    return p, cost


def project(work, case, ri):
    root = work / f"subject-{ri}"
    (root / "src").mkdir(parents=True)
    (root / "src/lib.rs").write_text("")
    records = members(case)
    client = work / "inputs" / key(records[0])
    api = work / "inputs" / key(records[ri + 1])
    lines = [
        "[workspace]",
        "[package]",
        'name="branchline_subject"',
        'version="0.0.0"',
        'edition="2021"',
        "publish=false",
        "[dependencies]",
        "client={package="
        + json.dumps(case["client"])
        + ", path="
        + json.dumps(str(client))
        + ", default-features="
        + json.dumps(case["defaults"])
        + "}",
        "[patch.crates-io]",
        json.dumps(case["api"]) + "={path=" + json.dumps(str(api)) + "}",
        "[features]",
        *(json.dumps(f) + '=["client/' + f + '"]' for f in case["flags"]),
    ]
    (root / "Cargo.toml").write_text("\n".join(lines) + "\n")
    invoke(root, ["cargo", "generate-lockfile", "--offline"], work / "resolution")
    return root, client, api


def locked(case, ri, lockfile):
    data = tomllib.loads(lockfile)
    packages = data["package"]
    require(not data.get("patch", {}).get("unused"), "Cargo ignored the patch")
    path_packages = {(p["name"], p["version"]) for p in packages if "source" not in p}
    require(
        path_packages
        == {
            ("branchline_subject", "0.0.0"),
            (case["client"], case["version"]),
            (case["api"], case["versions"][ri]),
        },
        "unexpected path dependency",
    )
    allowed = {(p["package"], p["version"], p["sha256"]) for p in dependencies(case)}
    for p in packages:
        if "source" in p:
            require(
                p["source"] == "registry+https://github.com/rust-lang/crates.io-index"
                and (p["name"], p["version"], p["checksum"]) in allowed,
                "unlocked registry dependency",
            )


def observe(work, case, paths):
    """Grant grouped Cargo a perfect partition from a full, untimed resolution pass."""
    result = []
    for ri, (root, client, api) in enumerate(paths):
        lock = (root / "Cargo.lock").read_text()
        locked(case, ri, lock)
        trees = []
        for mask in range(1 << len(case["flags"])):
            p, _ = invoke(
                root,
                [
                    "cargo",
                    "tree",
                    "--offline",
                    "--locked",
                    "--edges",
                    "normal",
                    "--prefix",
                    "depth",
                    "--depth",
                    "2",
                    "--format",
                    "{p}|{f}",
                    "--no-dedupe",
                    "--target",
                    host(),
                    *flags(case, mask),
                ],
                work / "resolution",
            )
            # Match the full paths first. Keep only relocatable direct path edges.
            pair = []
            for line in p.stdout.splitlines():
                name, _, values = line.rpartition("|")
                if name.startswith("1") or (name.startswith("2") and name.endswith(f" ({api})")):
                    if name.startswith("1"):
                        require(name.endswith(f" ({client})"), "unrecognized client edge")
                    pair.append(name.split(" (")[0] + "|" + values)
            parse_pair(case, ri, pair)
            trees.append(pair)
        require(lock == (root / "Cargo.lock").read_text(), "tree changed the lock")
        result.append(dict(lockfile=lock, trees=trees))
    return result


def parse_pair(case, ri, pair):
    keys = [f"1{case['client']} v{case['version']}", f"2{case['api']} v{case['versions'][ri]}"]
    require([line.partition("|")[0] for line in pair] == keys, "wrong normal dependency path")
    return tuple(tuple(sorted(filter(None, line.partition("|")[2].split(",")))) for line in pair)


def groups(case, ri, record):
    locked(case, ri, record["lockfile"])
    resolutions = [parse_pair(case, ri, row) for row in record["trees"]]
    require(len(resolutions) == 1 << len(case["flags"]), "incomplete Cargo feature graph")
    owners = {}
    assignments = []
    for mask, pair in enumerate(resolutions):
        require(set(features(case, mask)) <= set(pair[0]), "missing client feature")
        assignments.append(owners.setdefault(pair, mask))
    return resolutions, assignments


SCHEDULE = re.compile(r"running `(.*?)` on branchline_subject \((\d+)/(\d+)\)")


def bind_commands(case, stderr, builds, arm, client):
    """Cargo has no successful client artifact on failure. Keep its actual compiler inputs."""
    if all(b["success"] for b in builds):
        return
    n = -1 if arm == "hack" else 0
    for line in stderr.splitlines():
        if SCHEDULE.search(line):
            n += 1
            continue
        cmd = re.fullmatch(r"\s*Running `(.*)`", line)
        if not cmd or "--crate-name " not in line:
            continue
        require(0 <= n < len(builds), "compiler outside scheduled job")
        if builds[n]["success"]:
            continue
        args = shlex.split(cmd[1])
        name = case["client"].replace("-", "_")
        if "--crate-name" not in args or args[args.index("--crate-name") + 1] != name:
            continue
        require(
            "compiler" not in builds[n] and str(client / "src/lib.rs") in args,
            "ambiguous failed client compiler or source",
        )

        def after(label):
            return [value for key, value in zip(args, args[1:]) if key == label]

        cfg = [
            json.loads(v.removeprefix("feature="))
            for v in after("--cfg")
            if v.startswith("feature=")
        ]
        (identity,) = [a[9:] for a in after("-C") if a.startswith("metadata=")]
        api = case["api"].replace("-", "_")
        (dependency,) = [v.split("=", 1)[1] for v in after("--extern") if v.startswith(api + "=")]
        builds[n]["compiler"] = dict(
            name=name, features=sorted(cfg), unit=identity, api=Path(dependency).name
        )
    require(all(b["success"] or "compiler" in b for b in builds), "missing failed rustc command")


def commands(stderr):
    jobs = []
    for line in stderr.splitlines():
        match = SCHEDULE.search(line)
        if match:
            args = shlex.split(match[1])
            require(int(match[2]) == len(jobs) + 1, "out of order cargo-hack invocation")
            jobs.append(args[1:])
    require(jobs, f"cargo-hack gave no schedule {stderr[-500:]}")
    return jobs


def events(stdout, paths):
    """Retain compiler evidence for each role. Drop progress, absolute paths and non-errors."""
    lib = {
        d / "Cargo.toml": label for d, label in zip(paths, ("root", "client", "api"), strict=True)
    }
    result = []
    pending = []
    for line in stdout.splitlines():
        item = json.loads(line)
        reason = item["reason"]
        if reason == "build-finished":
            result.append(dict(success=item["success"], events=pending))
            pending = []
        elif reason in ("compiler-message", "compiler-artifact"):
            label = lib.get(Path(item["manifest_path"]).resolve())
            if reason == "compiler-message" and item["message"]["level"] == "error":
                msg = item["message"]
                require(
                    label == "client" and msg.get("code") and "lib" in item["target"]["kind"],
                    f"unexpected error in {label} {msg['message'][:200]}",
                )
                pending.append(dict(role=label, error=msg["code"]["code"]))
            elif reason == "compiler-artifact" and label and "lib" in item["target"]["kind"]:
                event = dict(role=label, features=sorted(item["features"]))
                if label == "api":
                    (event["file"],) = [
                        Path(f).name for f in item["filenames"] if f.endswith(".rmeta")
                    ]
                pending.append(event)
    require(not pending and result, "unfinished Cargo event stream")
    return result


CHECK = ["check", "--offline", "--locked", "--lib", "--message-format=json"]


def measure(arm, target, paths, case, mapping):
    rows = []
    for ri, project_paths in enumerate(paths):
        root = project_paths[0]
        lock = mapping[ri]["lockfile"]
        require(lock == (root / "Cargo.lock").read_text(), "different initial lock")
        _, owners = groups(case, ri, mapping[ri])
        commands_to_time = (
            [["cargo", "hack", *CHECK, "--feature-powerset", "--keep-going"]]
            if arm == "hack"
            else [["cargo", *CHECK, *flags(case, m)] for m in sorted(set(owners))]
        )
        calls = []
        for command in commands_to_time:
            p, cost = invoke(root, command, target, (0, 1, 101))
            schedule = commands(p.stderr) if arm == "hack" else [command[1:]]
            try:
                observed = events(p.stdout, project_paths)
                bind_commands(case, p.stderr, observed, arm, project_paths[1])
            except (ValueError, KeyError) as e:
                raise ValueError(f"{e} {p.stderr[-460:]}") from e
            calls.append(dict(schedule=schedule, builds=observed, exit=p.returncode, **cost))
        require(lock == (root / "Cargo.lock").read_text(), "changed control lock")
        rows.append(calls)
    return rows
