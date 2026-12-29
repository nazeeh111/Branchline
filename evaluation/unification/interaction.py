#!/usr/bin/env python3
"""Cross two independently sufficient requests for serde/derive with one unchanged client."""

import argparse
import itertools
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from asof import invoke, manifest, sources
from build import cargo, digest, parse
from historical_index import PINS, advance, restore
from registry import IMAGE, lockfile, notice, tree
from resolve import HOST, candidates, identity, require, write

TOOLCHAIN = "1.92.0"
SIDES = ("before", "after")
CELLS = list(itertools.product(SIDES, repeat=2))


def axes():
    left = candidates()[23]
    right = {**left, **{s: PINS["url"][s]["crate"] for s in SIDES}}
    return left, right


def resolve(local, base, a, b):
    home = base / "home"
    home.mkdir()
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="history"\n[source.history]\nlocal-registry='
        + json.dumps(str(local.resolve()))
        + "\n"
    )
    # No pin dependencies in the witness. Change only its lockfile using
    # Cargo's ordinary update command, and retain all four resulting files.
    for x, y in CELLS:
        root = base / (x + "-" + y)
        (root / "src").mkdir(parents=True)
        (root / "src/lib.rs").write_bytes(b"")
        (root / "Cargo.toml").write_text(manifest(a))
        for cmd in (
            ["generate-lockfile"],
            ["update", "-p", "serde_with", "--precise", a[x]["version"]],
            ["update", "-p", "url", "--precise", b[y]["version"]],
        ):
            proc = subprocess.run(
                ["cargo", *cmd, "--offline"],
                cwd=root,
                env=dict(os.environ, CARGO_HOME=str(home)),
                text=True,
                capture_output=True,
                timeout=180,
            )
            require(proc.returncode == 0, f"resolution of {x}-{y} failed: {proc.stderr[:550]}")
        print("Resolved", x, y, digest(root / "Cargo.lock"))


def audit(root, a, b, result):
    ordinary = None
    reference = None
    for x, y in CELLS:
        name = x + "-" + y
        p = root / name
        require(
            (p / "Cargo.toml").read_text() == manifest(a)
            and (p / "src/lib.rs").read_bytes() == b"",
            "consumer changed",
        )
        version, packages = lockfile(p / "Cargo.lock", a, x)
        require(
            (version, packages) == lockfile(p / "Cargo.lock", b, y), "different release selection"
        )
        require(
            [v for k, v in packages if k == "serde_with_macros"] == [a[x]["version"]],
            "macro version drift",
        )
        fixed = {
            (key, v): sha
            for (key, v), sha in packages.items()
            if key not in ("serde_with", "serde_with_macros", "url")
        }
        if ordinary is None:
            ordinary = fixed
        require(ordinary == fixed, "unrelated dependency version drift")
        row = result[name]
        want = sorted(
            identity(z[part]).replace("-" + z[part]["version"], " v" + z[part]["version"])
            for z, part in ((a, x), (b, y))
            if part == "before"
        )
        require(row["derive_sources"] == want, "different direct feature requesters")
        require(
            row["lock"] == digest(p / "Cargo.lock")
            and row["verdict"] == ("pass" if want else "fail"),
            "incorrect verdict or lock",
        )
        require(
            row["artifacts"]["api"] == row["tree"]["api"]
            and row["artifacts"]["serde"] == row["tree"]["serde"]
            and ("derive" in row["artifacts"]["serde"]) == bool(want),
            "shared artifact and normal graph disagree",
        )
        controls = [row["tree"][k] for k in ("client", "api", "url")]
        if reference is None:
            reference = controls
        require(reference == controls, "different direct feature policy")
        if not want:
            require(
                any(
                    d["code"] == "E0277"
                    and d["file"] == "src/client/endpoints/playlist.rs"
                    and d["line"] == 134
                    and "Playlist" in d["message"]
                    for d in row["diagnostics"]
                ),
                "different failure location",
            )
    require(set(result) == {f"{a}-{b}" for a, b in CELLS}, "missing or spurious cell")
    return len(ordinary)


def run(root, archive, parent_file):
    a, b = axes()
    rust = subprocess.check_output(["rustc", "-vV"], text=True)
    require(
        rust.startswith("rustc " + TOOLCHAIN + " ") and "host: " + HOST in rust, "wrong toolchain"
    )
    require(
        subprocess.check_output(["cargo", "-V"], text=True).startswith("cargo " + TOOLCHAIN + " "),
        "wrong Cargo",
    )
    runtime = Path(
        subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
    ).resolve()
    root.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="bl-two-changes-") as t:
        base = Path(t).resolve()
        local = base / "index-data"
        data, proof = restore(archive, local, b["before"], b["after"], parent_file=parent_file)
        advance(local, data, proof)
        write(root / "index.json", proof)
        resolve(local, base, a, b)
        shutil.rmtree(local)
        shutil.rmtree(base / "home")
        vendor = base / "vendor"
        vendor.mkdir()
        for x, y in CELLS:
            cargo(
                base / (x + "-" + y),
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
        result = {}
        for x, y in CELLS:
            name = x + "-" + y
            p = base / name
            shutil.copytree(p, root / name)
            version, _ = lockfile(p / "Cargo.lock", a, x)
            lockfile(p / "Cargo.lock", b, y)
            graph = tree(p, a, x, version)
            right = tree(p, b, y, version)
            require(
                graph["client"] == right["client"] and graph["serde"] == right["serde"],
                "inconsistent normal dependencies",
            )
            graph["url"] = right["api"]
            proc = invoke(runtime, base, name, TOOLCHAIN)
            rec = parse(proc, {**a, "after": a[x]}, name, version, directory="vendor")
            rec.update(
                lock=digest(p / "Cargo.lock"), tree=graph, derive_sources=sources(p, version)
            )
            result[name] = rec
            notice(
                "Interaction",
                [
                    a[x]["version"],
                    b[y]["version"],
                    rec["verdict"],
                    rec["derive_sources"],
                    graph,
                    rec["diagnostics"][:1],
                    rec.get("detail", ""),
                ],
            )
        write(root / "summary.json", dict(rust=rust, image=IMAGE, cells=result))
        return audit(root, a, b, result)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--archive", type=Path)
    p.add_argument("--parent-file", type=Path)
    args = p.parse_args()
    if args.archive:
        run(args.output, args.archive, args.parent_file)
    result = json.loads((args.output / "summary.json").read_text())
    count = audit(args.output, *axes(), result["cells"])
    notice("Unchanged", count)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notice("Incomplete", str(exc)[:820])
        raise
