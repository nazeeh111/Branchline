#!/usr/bin/env python3
"""Freeze unseen lock pairs without compiling clients or consulting compiler outcomes."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unification"))
from build import digest  # noqa: E402
from registry import CRATES, notice  # noqa: E402
from resolve import HOST, identity, require, write  # noqa: E402
from survey import inventory  # noqa: E402

SHARDS = 6


def clients():
    rows, _ = inventory()
    selected = {
        n: r
        for n, r in enumerate(rows)
        if r["kind"] == "union"
        and r["defaults"]
        and (r["shared"], r["feature"]) == ("serde", "derive")
        and 10 <= r["direct"] <= 15
    }
    require(
        len(selected) == len({r["client"]["package"] for r in selected.values()}) == 57,
        "different extended cohort",
    )
    return selected


def execute(root, *args):
    p = subprocess.run(["cargo", *args], cwd=root, timeout=180, capture_output=True, text=True)
    if p.returncode != 0:
        message = next((s for s in p.stderr.splitlines() if s.startswith("error:")), "cargo failed")
        raise ValueError(message.replace(str(root), "<project>")[:200])
    return p


def wrapper(row, pin):
    c = row["client"]
    text = (
        '[workspace]\n[package]\nname="branchline_screen"\nversion="0.0.0"\nedition="2021"\n'
        "publish=false\n[dependencies]\n" + c["package"] + '="=' + c["version"] + '"\n'
    )
    if pin:
        old = row["before"]
        text += old["package"] + '={version="=' + old["version"] + '",default-features=false}\n'
    return text


def observe(root, row, side):
    c = row["client"]
    api = row[side]
    observation = execute(
        root,
        "tree",
        "--target",
        HOST,
        "--prefix",
        "depth",
        "-e",
        "normal",
        "--no-dedupe",
        "--depth",
        "2",
        "--format",
        "{p}\t{f}|",
    )
    if "missing a lib target" in observation.stderr:
        raise ValueError("no library")
    lock = tomllib.loads((root / "Cargo.lock").read_text())["package"]
    units = {
        (p["name"], p["version"]): p.get("checksum") for p in lock if p.get("source") == CRATES
    }
    require(len(units) == len(lock) - 1, "non-registry dependency")
    selected = next(p for p in lock if "source" not in p)
    require(selected["dependencies"] == [c["package"]], "root must contain only the client")
    for entry in (c, api):
        require(
            units.get((entry["package"], entry["version"])) == entry["sha256"], "different release"
        )

    def unit(prefix):
        names = [
            s for s in observation.stdout.splitlines() if s.startswith(prefix) and s.endswith("|")
        ]
        if len(names) != 1:
            raise ValueError("missing edge or ambiguous unit " + prefix)
        name, _, flags = names[0].removesuffix("|").partition("\t")
        return name, sorted(filter(None, flags.split(",")))

    name, flags = unit("1" + c["package"] + " v")
    dependency, requested = unit("2" + api["package"] + " v")
    shared, active = unit("2serde v")
    require(
        name == f"1{c['package']} v{c['version']}"
        and dependency == f"2{api['package']} v{api['version']}",
        "selected client or dependency release drift",
    )
    require(
        digest(root / "Cargo.lock") and (root / "Cargo.toml").read_text() == wrapper(row, False),
        "unexpected manifest",
    )
    return dict(
        lock=digest(root / "Cargo.lock"),
        client=flags,
        api=requested,
        shared=shared[1:],
        active=active,
        packages=len(units),
    )


def inspect(n, row, output):
    with tempfile.TemporaryDirectory(prefix="lock-screen-") as tmp:
        root = Path(tmp).resolve()
        (root / "src").mkdir()
        (root / "src/lib.rs").touch()
        dest = output / f"{n:04}"
        dest.mkdir()
        record = {
            "client": identity(row["client"]),
            "old": identity(row["before"]),
            "new": identity(row["after"]),
        }
        try:
            (root / "Cargo.toml").write_text(wrapper(row, True))
            execute(root, "generate-lockfile")
            (root / "Cargo.toml").write_text(wrapper(row, False))
            record["before"] = observe(root, row, "before")
            shutil.copyfile(root / "Cargo.lock", dest / "before.lock")
            execute(
                root,
                "update",
                "--package",
                row["before"]["package"] + "@" + row["before"]["version"],
                "--precise",
                row["after"]["version"],
            )
            record["after"] = observe(root, row, "after")
            shutil.copyfile(root / "Cargo.lock", dest / "after.lock")
            a, b = record["before"], record["after"]
            if a["shared"] != b["shared"] or a["client"] != b["client"]:
                status = "drift"
            elif "derive" not in a["active"]:
                status = "absent"
            elif "derive" in b["active"]:
                status = "still-enabled"
            else:
                status = "lost"
        except (ValueError, subprocess.TimeoutExpired) as exc:
            status = "no-library" if str(exc) == "no library" else "unresolved"
            record["reason"] = str(exc)[:220]
        record["state"] = status
        write(dest / "record.json", record)
        notice("Frozen", [n, record])
        return status


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("shard", type=int, choices=range(SHARDS))
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.mkdir(parents=True)
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    rows = clients()
    selected = list(rows)[args.shard :: SHARDS]
    states = {n: inspect(n, rows[n], args.output) for n in selected}
    write(args.output / "summary.json", dict(shard=args.shard, states=states))
    notice("States", [args.shard, dict(Counter(states.values()))])


if __name__ == "__main__":
    main()
