#!/usr/bin/env python3
"""Validate distribution artifacts offline, without executing any code inside them."""

import argparse
import hashlib
import json
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))
import observed_cases  # noqa: E402
import sweep  # noqa: E402
import wide  # noqa: E402
from replay import require  # noqa: E402
from verify import validate  # noqa: E402

VERSION = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
PREFIX = "branchline-" + VERSION
HOSTS = [
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
    "aarch64-apple-darwin",
    "x86_64-apple-darwin",
]
KINDS = ["arrow", "wide", "native", "sweep", "history", "discovery", "revisions"]
ASSETS = sorted(
    [f"{PREFIX}-{k}.zip" for k in ["demo", *KINDS]]
    + [f"{PREFIX}-{target}.tar.gz" for target in HOSTS]
)


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text())


def clean_name(name):
    path = PurePosixPath(name)
    require(
        not path.is_absolute()
        and path.parts
        and ".." not in path.parts
        and "\\" not in name
        and str(path) == name.rstrip("/")
        and not any(c in name for c in ("\0", "\n", "\r")),
        f"unexpected archive path {name!r}",
    )


def extract(path, dest):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        require(
            0 < len(entries) < 12000 and sum(i.file_size for i in entries) < 110_000_000,
            "unexpected archive size",
        )
        names = set()
        for item in entries:
            clean_name(item.filename)
            filename = item.filename.rstrip("/")
            require(
                filename not in names
                and "profiles/" not in item.filename
                and not stat.S_ISLNK(item.external_attr >> 16),
                "unexpected archive entry",
            )
            names.add(filename)
            if item.is_dir():
                continue
            data = archive.read(item)
            for marker in (
                b"github_pat_",
                b"ghp_",
                b"BEGIN PRIVATE KEY",
                b"/home/runner/",
                b"/Users/",
            ):
                require(marker not in data, f"possible local or credential data in {filename}")
            target = dest / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as file:
                file.write(data)


def source_commit(path, expected):
    sha = path.read_text().strip()
    require(
        re.fullmatch("[a-f0-9]{40}", sha) and (not expected or sha == expected),
        "wrong source commit",
    )
    return sha


def verify_reports(root):
    results = {}
    for path in sorted(root.rglob("report.json")):
        result = validate(path.parent, [], False)
        results[path.parent.relative_to(root).as_posix()] = result
    require(results, "no compiler reports")
    return results


def evidence(kind, path, commit=None):
    require(kind in KINDS, "unknown study")
    manifest = read(ROOT / "releases" / ("v" + VERSION) / "studies.json")
    expected = manifest["studies"][kind]
    require(
        (not commit or manifest["commit"] == commit)
        and path.stat().st_size == expected["bytes"]
        and digest(path) == expected["sha256"],
        f"wrong {kind} study or archive",
    )
    with tempfile.TemporaryDirectory(prefix="branchline-data-") as tmp:
        # Mirror the original nesting. Relative plan and report references
        # resolve under one disposable tree even on a machine without Rust.
        base = Path(tmp).resolve() / "evaluation"
        tree = base.parent / "work/wide" if kind == "wide" else base / "results/scale-ci"
        extract(path, tree)
        stamp = tree / ("arrow/commit.txt" if kind == "arrow" else "commit.txt")
        sha = source_commit(stamp, manifest["commit"])
        if kind == "sweep":
            shutil.copytree(ROOT / "evaluation/plans", base / "plans")
            shutil.copyfile(ROOT / "evaluation/scaling.json", base / "scaling.json")
            with patch.object(sweep, "HERE", base):
                sweep.process(tree, None, False)
            info = read(tree / "summary.json")
            require(
                info == read(ROOT / "evaluation/results/scaling/summary.json")
                and len(info["rows"]) == 51
                and info["profile"] == "full"
                and sum(r["builds"] for r in info["rows"]) == 30624,
                "scaling archive differs from the published trial records",
            )
        elif kind == "wide":
            current = base / "plans" / "arrayvec-wide.json"
            current.parent.mkdir(parents=True)
            shutil.copyfile(wide.PLAN, current)
            with (
                patch.object(wide, "PLAN", current),
                patch.object(sys, "argv", ["wide", str(tree)]),
            ):
                wide.main()
            require(read(tree / "summary.json")["control"]["cargo_checks"] == 512, "missing sample")
        else:
            results = verify_reports(tree)
            if kind == "native":
                for name in ("plain", "incremental"):
                    require(results[name]["audits"] == 120, "missing native audit")
                directory = tree / "observations"
                for name in observed_cases.CASES:
                    for mode in ("fresh", "incremental", "no-probes"):
                        k = name + "-" + mode
                        found = observed_cases.inspect(
                            directory / k, name, False, mode != "no-probes"
                        )
                        require(
                            found == read(directory / "summary.json")[k], "wrong native observation"
                        )
            elif kind == "history":
                require(
                    results["inventory/comparison"]["comparisons"] == dict(regressed=9, retained=9)
                    and results["prost-reflect"]["witnesses"] == 8
                    and results["protoc-gen-prost"]["witnesses"] == 1,
                    "wrong downstream count",
                )
            elif kind == "arrow":
                require(
                    results["arrow/54.2.0"]["witnesses"] == 1
                    and results["arrow/54.2.1"]["comparisons"] == dict(unresolved=1)
                    and results["arrow/54.3.0"]["comparisons"] == dict(unresolved=1)
                    and results["investigate/54.2.0"]["witnesses"] == 1
                    and results["investigate/discovery/check"]["witnesses"] == 5,
                    "wrong Chrono evidence",
                )
                for root in ("arrow", "investigate"):
                    for case in read(tree / root / "receipt.json")["results"]:
                        require(
                            digest(tree / root / case["arrow_arith"] / "report.json")
                            == case["report_sha256"],
                            "unexpected report digest",
                        )
                repaired = tree / "investigate/54.2.0/witnesses/0000/repair.patch"
                require("ChronoDateExt::quarter(&d)" in repaired.read_text(), "wrong Arrow patch")
            elif kind == "discovery":
                require(
                    read(tree / "ryu/discovery.json")["probes"] == 0
                    and results["base64/legacy"]["witnesses"] == 1
                    and read(tree / "api-lints.json")["tool"] == "cargo-semver-checks 0.52.0",
                    "unexpected discovery controls",
                )
            elif kind == "revisions":
                for name in ("plain", "incremental"):
                    require(
                        results[name]["comparisons"] == dict(regressed=246, retained=266)
                        and results[name]["witnesses"] == 56,
                        "revision comparison drift",
                    )
                require(results["incremental"]["audits"] == 544, "missing independent audit")
        print("Verified", kind, sha, digest(path))
        return sha


def binaries(path, host, commit):
    prefix = f"{PREFIX}-{host}/"
    with tarfile.open(path, "r:gz") as archive:
        entries = archive.getmembers()
        require(
            0 < len(entries) < 180
            and sum(i.size for i in entries) < 80_000_000
            and len(set(i.name for i in entries)) == len(entries),
            "invalid package size or names",
        )
        for item in entries:
            clean_name(item.name)
            require(item.name.startswith(prefix) and item.isfile(), "unexpected source tree member")
        build = archive.extractfile(prefix + "BUILD.txt").read().decode()
        require(
            build.splitlines()[0] == commit and f"host: {host}" in build,
            "wrong binary host or commit",
        )
        for binary in ["branchline", "cargo-branchline"]:
            item = archive.getmember(prefix + "bin/" + binary)
            require(item.size > 300000 and item.mode == 0o755, "missing executable")
            header = archive.extractfile(item).read(20)
            arm = host.startswith("aarch64-")
            if host.endswith("-darwin"):
                valid = header[:4] == bytes.fromhex("cffaedfe") and int.from_bytes(
                    header[4:8], "little"
                ) == (0x0100000C if arm else 0x01000007)
            else:
                valid = header[:6] == b"\x7fELF\x02\x01" and int.from_bytes(
                    header[18:20], "little"
                ) == (183 if arm else 62)
            require(valid, f"unexpected machine type for {host}/{binary}")
        for f in [
            "compiler/driver.rs",
            "compiler/graph.rs",
            "compiler/build.sh",
            "LICENSE-MIT",
            "LICENSE-APACHE",
            "src/web/OFL.txt",
            "evaluation/verify.py",
            "evaluation/query_graph.py",
            "evaluation/check_records.py",
            "evaluation/observations.py",
            "evaluation/replay.py",
            "evaluation/certificate.py",
            "evaluation/family_sets.py",
            "examples/pulse/plan.json",
            "examples/dial/plan.json",
        ]:
            require(
                archive.extractfile(prefix + f).read() == (ROOT / f).read_bytes(), f"stale file {f}"
            )
    print("Verified", host, commit, digest(path))


def demo(path, commit):
    with tempfile.TemporaryDirectory(prefix="branchline-example-") as tmp:
        extract(path, Path(tmp))
        root = Path(tmp) / (PREFIX + "-demo")
        source_commit(root / "commit.txt", commit)
        runs = verify_reports(root)
        require(
            runs["report"]["audits"] == 120
            and runs["report"]["witnesses"] == 1
            and runs["dial"]["comparisons"] == dict(retained=1, regressed=1)
            and (root / "dial/witnesses/0000/repair.patch").is_file(),
            "incomplete example",
        )
    print("Verified", path.name)


def inventory(folder, commit):
    require(re.fullmatch("[a-f0-9]{40}", commit), "expected full release commit")
    require(
        sorted(p.name for p in folder.iterdir() if p.name != "SHA256SUMS") == ASSETS,
        "unexpected asset inventory",
    )
    sums = "".join(f"{digest(folder / name)}  {name}\n" for name in ASSETS)
    if (folder / "SHA256SUMS").exists():
        require((folder / "SHA256SUMS").read_bytes() == sums.encode(), "checksum mismatch")
    for host in HOSTS:
        binaries(folder / f"{PREFIX}-{host}.tar.gz", host, commit)
    demo(folder / f"{PREFIX}-demo.zip", commit)
    for kind in KINDS:
        evidence(kind, folder / f"{PREFIX}-{kind}.zip")
    return sums


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    classes = p.add_subparsers(dest="mode", required=True)
    single = classes.add_parser("evidence")
    single.add_argument("kind", choices=KINDS)
    single.add_argument("commit")
    single.add_argument("archive", type=Path)
    all_files = classes.add_parser("release")
    all_files.add_argument("commit")
    all_files.add_argument("folder", type=Path)
    all_files.add_argument("--write", action="store_true", help="create a new checksum file")
    args = p.parse_args()
    if args.mode == "evidence":
        evidence(args.kind, args.archive, args.commit)
    else:
        manifest = inventory(args.folder, args.commit)
        if args.write:
            with (args.folder / "SHA256SUMS").open("x") as f:
                f.write(manifest)
        else:
            require((args.folder / "SHA256SUMS").is_file(), "missing checksum file")
        print("Verified", len(ASSETS), "release assets and checksum inventory")
