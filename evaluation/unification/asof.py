#!/usr/bin/env python3
"""Let unpinned transitive dependencies resolve on both sides of publication."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

from build import cargo, container, digest, parse
from historical_index import PINS, advance, restore
from registry import IMAGE, PHASES, compare, lockfile, notice, tree
from resolve import HOST, candidates, identity, require, write

CASES = {
    "config": ("1.89.0", [1, 4, 5]),
    "serde_with": ("1.76.0", [23, 29]),
    "url": ("1.92.0", [23]),
}


def manifest(row, serde=None):
    client = row["client"]
    txt = f"""[workspace]
[package]
name="branchline_probe"
version="0.0.0"
edition="2021"
publish=false

[dependencies]
{client["package"]}="={client["version"]}"
"""
    if serde:
        txt += f'serde={{ version="={serde}", default-features=false, features=["derive"] }}\n'
    return txt


def solve(row, base, phase, registry):
    version, reference = None, None
    # Separate homes prevent Cargo carrying a registry cache across the instant.
    with tempfile.TemporaryDirectory(prefix="branchline-local-index-") as tmp:
        home = Path(tmp)
        (home / "config.toml").write_text(
            '[source.crates-io]\nreplace-with="history"\n[source.history]\nlocal-registry='
            + json.dumps(str(registry.resolve()))
            + "\n"
        )
        for name in [phase, "update", "request", "withdraw"] if phase == "after" else [phase]:
            path = base / name
            if name in ("request", "withdraw", "update"):
                shutil.copytree(base / ("before" if name == "update" else "after"), path)
                if name == "request":
                    (path / "Cargo.toml").write_text(manifest(row, version))
                elif name == "withdraw":
                    continue
            else:
                (path / "src").mkdir(parents=True)
                (path / "src/lib.rs").write_bytes(b"")
                (path / "Cargo.toml").write_text(manifest(row))
            command = ["generate-lockfile"]
            if name == "update":
                command = ["update", "-p", row["after"]["package"]]
            proc = subprocess.run(
                ["cargo", *command, "--offline"],
                cwd=path,
                env=dict(os.environ, CARGO_HOME=tmp),
                text=True,
                capture_output=True,
                timeout=180,
            )
            require(proc.returncode == 0, f"historical {name} resolution: {proc.stderr[:620]}")
            doc = tomllib.loads((path / "Cargo.lock").read_text())
            chosen = [p["version"] for p in doc["package"] if p["name"] == row[phase]["package"]]
            notice("Resolved", [identity(row["client"]), name, chosen, len(doc["package"])])
            v, inputs = lockfile(path / "Cargo.lock", row, phase)
            if name == phase:
                version, reference = v, inputs
            else:
                require(
                    v == version and inputs == reference,
                    "update or feature control changed package versions",
                )
    return version


def invoke(runtime, root, phase, toolchain):
    path = "/historical/bin:/usr/local/bin:/usr/bin:/bin"
    cmd = [
        *container(root, phase),
        "--mount",
        f"type=bind,src={runtime},dst=/historical,readonly",
        "-e",
        "PATH=" + path,
        IMAGE,
        "sh",
        "-ec",
        'test "$(rustc -V | cut -d" " -f2)" = '
        + toolchain
        + ' && test "$(cargo -V | cut -d" " -f2)" = '
        + toolchain
        + " || exit 3; exec cargo check --locked --offline --lib --message-format=json",
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=900)


def sources(root, version):
    text = cargo(
        root,
        "tree",
        "--locked",
        "--offline",
        "--target",
        HOST,
        "--prefix",
        "depth",
        "--edges",
        "normal,features",
        "--invert",
        "serde@" + version,
        "--depth",
        "2",
        "--format",
        "{p}",
    )
    selected = False
    parents = []
    for line in text.splitlines():
        if line.startswith("1"):
            selected = line.removesuffix(" (*)") == '1serde feature "derive"'
        if line.startswith("2") and selected:
            parents.append(line[1:].removesuffix(" (*)").replace(str(root), "./"))
    return sorted(set(parents))


def check(n, row, base, output, runtime, toolchain):
    name = identity(row["client"])
    dest = output / name
    dest.mkdir()
    vendor = base / "vendor"
    vendor.mkdir()
    for side in ("before", "after", "request"):
        cargo(
            base / side,
            "vendor",
            "--quiet",
            "--locked",
            "--versioned-dirs",
            "--no-delete",
            str(vendor),
        )
    (base / ".cargo").mkdir()
    (base / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="vendor"\n'
    )
    data = {}
    for phase in (*PHASES, "update"):
        root = base / phase
        version, packages = lockfile(root / "Cargo.lock", row, phase)
        flags = tree(root, row, phase, version)
        shutil.copytree(root, dest / phase)
        proc = invoke(runtime, base, phase, toolchain)
        r = parse(proc, row, phase, version, directory="vendor")
        r["lock"] = digest(root / "Cargo.lock")
        r["tree"] = flags
        r["derive_sources"] = sources(root, version)
        print("Direct requests", name, phase, json.dumps(r["derive_sources"]), flush=True)
        notice(
            "Historical",
            [
                name,
                phase,
                r["verdict"],
                version,
                len(packages),
                flags["serde"],
                r["diagnostics"][:1],
                r.get("detail", ""),
            ],
        )
        data[phase] = r
    require(
        len({digest(base / k / "Cargo.toml") for k in ("before", "after", "withdraw", "update")})
        == 1,
        "consumer manifest drift",
    )
    inputs = {k: data[k] for k in PHASES}
    state = compare(inputs, False)
    if (
        state == "different-features"
        and compare(inputs, True) == "passes-both"
        and data["after"] == data["withdraw"]
    ):
        state = "still-enabled"
    equal = data["update"] == data["after"]
    write(
        dest / "record.json",
        dict(
            index=n,
            client=name,
            toolchain=toolchain,
            state=state,
            identical_update=equal,
            results=data,
        ),
    )
    return [name, state, equal]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--api", choices=CASES, required=True)
    p.add_argument("--parent-file", type=Path)
    p.add_argument("--hypothesis", type=int, help="a frozen registry screen index")
    args = p.parse_args()
    toolchain, cohort = CASES[args.api]
    require(
        subprocess.check_output(["cargo", "-V"], text=True).startswith("cargo " + toolchain + " "),
        "wrong Cargo toolchain",
    )
    runtime = Path(
        subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
    ).resolve()
    rust = subprocess.check_output(["rustc", "-vV"], text=True)
    require(
        rust.startswith("rustc " + toolchain + " ") and "host: " + HOST in rust,
        "wrong rustc version",
    )
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    rows = candidates()
    if args.hypothesis is not None:
        from survey import inventory

        rows, _ = inventory()
        require(0 <= args.hypothesis < len(rows) and args.api != "url", "unexpected index")
        cohort = [args.hypothesis]
    if args.api == "url":
        for phase in ("before", "after"):
            rows[23][phase] = PINS["url"][phase]["crate"]
    after = rows[cohort[0]]["after"]
    require(
        after["package"] == args.api and all(rows[n]["after"] == after for n in cohort),
        "mixed upgrade cohort",
    )
    args.output.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="branchline-asof-") as t:
        root = Path(t).resolve()
        reg = root / "registry"
        added, counts = restore(
            args.archive, reg, rows[cohort[0]]["before"], after, parent_file=args.parent_file
        )
        notice("Index", counts)
        write(args.output / "index.json", counts)
        for phase in ("before", "after"):
            for i in cohort:
                solve(rows[i], root / str(i), phase, reg)
            if phase == "before":
                advance(reg, added, counts)
        shutil.rmtree(reg)
        table = []
        for i in cohort:
            table.append(check(i, rows[i], root / str(i), args.output, runtime, toolchain))
            shutil.rmtree(root / str(i))
    notice("Publication", table)
    write(args.output / "summary.json", dict(rust=rust, cases=table, image=IMAGE))
    require(
        all(s in ("reproduced", "still-enabled") and exact for _, s, exact in table),
        "publication-day checks differ",
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notice("Incomplete", str(exc)[:820])
        raise
