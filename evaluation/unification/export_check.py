#!/usr/bin/env python3
"""Regenerate and independently compile the CLI's stock Cargo reproductions."""

import argparse
import json
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path

from build import cargo, container, digest
from catalog import DATA, read
from registry import CRATES, IMAGE, notice
from resolve import HOST, require, write

GROUPS = {"1.76.0": 1, "1.89.0": 1, "1.92.0": 1, "1.94.0": 3}


def client_name(entry, item):
    version = tomllib.loads(item["manifest"])["dependencies"][entry["client"]]
    require(version.startswith("="), "unpinned client")
    return entry["client"] + "-" + version[1:]


def compare(entry, root, blocks):
    expected = dict(
        entry, projects=[{k: p[k] for k in ("name", "diagnostic")} for p in entry["projects"]]
    )
    require(expected == read(root / "case.json"), "changed case identity")
    require(
        (root / "README.md").is_file() and not (root / ".branchline-running").exists(),
        "incomplete export",
    )
    for item in entry["projects"]:
        path = root / item["name"]
        require(
            (path / "Cargo.toml").read_text() == item["manifest"]
            and (path / "Cargo.lock").read_text()
            == "[[package]]".join(blocks[i] for i in item["lock"])
            and (path / "src/lib.rs").read_bytes() == b"",
            "changed exported inputs",
        )
        lock = tomllib.loads((path / "Cargo.lock").read_text())
        coords = {
            f"{r['name']}-{r['version']}" for r in lock["package"] if r.get("source") == CRATES
        }
        require(
            len(coords) == len(lock["package"]) - 1 and client_name(entry, item) in coords,
            "unexpected package sources",
        )
        fields = item["name"].split("-")
        indices = (
            [int(k == "after") + i * 2 for i, k in enumerate(fields)]
            if entry["kind"] == "interaction"
            else [int(item["name"] != "before")]
        )
        require(
            {entry["releases"][i] for i in indices} == set(entry["releases"]) & coords,
            "different API selection",
        )


def compile_one(base, entry, item, runtime):
    name = item["name"]
    target = [] if entry["target"] == "host" else ["--target", entry["target"]]
    cmd = [
        *container(base, name),
        "--mount",
        f"type=bind,src={runtime},dst=/toolchain,readonly",
        "-e",
        "PATH=/toolchain/bin:/usr/local/bin:/usr/bin:/bin",
        IMAGE,
        "cargo",
        "check",
        "--locked",
        "--lib",
        "--offline",
        "--message-format=json",
        *target,
    ]
    p = subprocess.run(cmd, timeout=1000, text=True, capture_output=True)
    expected = item["diagnostic"]
    client = client_name(entry, item)
    manifest = "/input/vendor/" + client + "/Cargo.toml"
    statuses = []
    errors = []
    libs = set()
    for line in p.stdout.splitlines():
        msg = json.loads(line)
        if msg["reason"] == "build-finished":
            statuses.append(msg["success"])
        if msg["reason"] == "compiler-artifact" and "lib" in msg["target"]["kind"]:
            libs.add(msg["manifest_path"])
        if msg["reason"] != "compiler-message" or msg["message"]["level"] != "error":
            continue
        require(
            msg["manifest_path"] == manifest and "lib" in msg["target"]["kind"],
            "compiler failure outside the downstream library",
        )
        d = msg["message"]
        for span in d["spans"]:
            if span["is_primary"]:
                errors.append(
                    dict(
                        code=(d.get("code") or {}).get("code"),
                        file=Path(span["file_name"]).name,
                        line=span["line_start"],
                        column=span["column_start"],
                    )
                )
    success = expected is None
    require(
        statuses == [success]
        and p.returncode == (0 if success else 101)
        and ("internal compiler error" not in p.stderr and "signal:" not in p.stderr)
        and (
            (success and {manifest, "/input/" + name + "/Cargo.toml"} <= libs and not errors)
            or (not success and expected in errors and manifest not in libs)
        ),
        f"wrong stock result for {client}/{name} ({p.returncode}) {statuses}, want {expected}, "
        f"observed {errors[:3]} {p.stderr[-320:]}",
    )
    return dict(
        client=client,
        project=name,
        exit=p.returncode,
        lock=digest(base / name / "Cargo.lock"),
        diagnostic=expected,
    )


def test(entry, binary, blocks, runtime):
    with tempfile.TemporaryDirectory(prefix="bl-export-") as tmp:
        base = Path(tmp).resolve() / "cargo case"
        subprocess.run([binary, "reproduce", entry["id"], "--out", base], check=True)
        compare(entry, base, blocks)
        if runtime is None:
            return []
        vendor = base / "vendor"
        vendor.mkdir()
        for item in entry["projects"]:
            cargo(
                base / item["name"],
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
        results = [compile_one(base, entry, p, runtime) for p in entry["projects"]]
        compare(entry, base, blocks)
        notice("Replayed", [entry["id"], [r["exit"] for r in results]])
        return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("--toolchain", choices=GROUPS)
    p.add_argument("--shard", type=int, default=0)
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    data = read(DATA)
    binary = args.binary.resolve()
    public = json.loads(subprocess.check_output([binary, "reproduce", "--json"]))
    require(
        [d["id"] for d in public] == [d["id"] for d in data["cases"]], "catalog inventory mismatch"
    )
    runtime = None
    if args.toolchain:
        require(
            args.shard in range(GROUPS[args.toolchain]) and args.output,
            "invalid shard or missing measurement output",
        )
        os.environ.update(
            RUSTUP_TOOLCHAIN=args.toolchain,
            CARGO_TERM_COLOR="never",
            RUSTC_WRAPPER="",
            RUSTC_WORKSPACE_WRAPPER="",
        )
        runtime = Path(
            subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
        ).resolve()
        version = subprocess.check_output(["rustc", "-vV"], text=True)
        require(
            version.startswith("rustc " + args.toolchain + " ") and "host: " + HOST in version,
            "unexpected toolchain",
        )
    selected = [r for r in data["cases"] if not runtime or r["compiler"] == args.toolchain]
    ledger = []
    for entry in selected[args.shard :: GROUPS.get(args.toolchain, 1)]:
        ledger.extend(test(entry, binary, data["blocks"], runtime))
    if runtime:
        args.output.mkdir(parents=True)
        write(args.output / "results.json", dict(image=IMAGE, compiler=version, records=ledger))
    print("Exported and compared every selected project.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notice("Incomplete", str(exc)[:940])
        raise
