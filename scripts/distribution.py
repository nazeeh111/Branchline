#!/usr/bin/env python3
"""Validate distribution artifacts offline, without executing any code inside them."""

import argparse
import hashlib
import json
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evaluation"))
sys.path.insert(0, str(ROOT / "compiler"))
import release_studies  # noqa: E402
import reproduce  # noqa: E402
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
KINDS = release_studies.KINDS  # Historic 0.5.0 compiler evidence
ASSETS = sorted(
    [f"{PREFIX}-{k}.zip" for k in ["demo", "cases", "diagnoses", "edits"]]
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
    manifest = read(ROOT / "releases/v0.5.0" / "studies.json")
    expected = manifest["studies"][kind]
    source = expected["commit"]
    require(
        (not commit or source == commit)
        and path.stat().st_size == expected["bytes"]
        and digest(path) == expected["sha256"],
        f"wrong {kind} archive",
    )
    with tempfile.TemporaryDirectory(prefix="branchline-data-") as tmp:
        tree = Path(tmp) / "study"
        extract(path, tree)
        source_commit(tree / "commit.txt", source)
        release_studies.verify(tree, kind, ROOT / "releases/v0.5.0")
        print("Verified", kind, source, digest(path))
        return source


def registry_cases(path, commit):
    with tempfile.TemporaryDirectory(prefix="branchline-reproductions-") as tmp:
        extract(path, Path(tmp))
        reproduce.verify(Path(tmp) / reproduce.DIRECTORY, commit)


def binaries(path, host, commit, *, cli=False):
    prefix = PREFIX + "-" + ("cli-" if cli else "") + host + "/"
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
            build.splitlines()[0] == commit
            and f"host: {host}" in build.splitlines()
            and "target: " not in build,
            "wrong binary host or commit",
        )
        commands = ["bin/branchline", "bin/cargo-branchline"]
        if not cli:
            commands += ["bin/branchline-driver", "libexec/branchline-rustc"]
        require(
            {
                item.name[len(prefix) :]
                for item in entries
                if item.name.startswith((prefix + "bin/", prefix + "libexec/"))
            }
            == set(commands),
            "wrong executable inventory",
        )
        for binary in commands:
            item = archive.getmember(prefix + binary)
            require(item.size > 50000 and item.mode == 0o755, "missing executable")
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
            if host.endswith("-linux-gnu"):
                symbols = re.findall(
                    rb"GLIBC_(\d+(?:\.\d+)+)\x00", archive.extractfile(item).read()
                )
                require(
                    symbols and max(tuple(map(int, s.split(b"."))) for s in symbols) <= (2, 36),
                    "unexpected Linux runtime baseline",
                )
        require(
            prefix + "DRIVER-SOURCE.json" not in {i.name for i in entries},
            "expected a new native compiler build",
        )
        start = archive.extractfile(prefix + "START.md").read().decode()
        require(
            "branchline isolate " in start
            and "branchline preflight " in start
            and ("This preview contains" in start) == cli,
            "wrong quickstart",
        )
        for f in [
            "evaluation/diagnose/verify_locked.py",
            "docs/workspace-patches.md",
            "docs/diagnose.md",
            "examples/duo-auth/workspace.patch",
            "compiler/driver.rs",
            "compiler/dispatch.rs",
            "compiler/inputs.rs",
            "compiler/test_inputs.py",
            "compiler/CONDITIONAL.md",
            "docs/isolate.md",
            "docs/preflight.md",
            "docs/dispatch.md",
            "evaluation/isolate/dispatch_verify.py",
            "evaluation/isolate/dispatch_runtime.py",
            "evaluation/isolate/compare.rs",
            "evaluation/isolate/priority/Cargo.toml",
            "evaluation/isolate/priority/src/lib.rs",
            "evaluation/isolate/preflight.py",
            "evaluation/isolate/project_evidence.py",
            "evaluation/isolate/migration_evidence.py",
            "evaluation/isolate/verify.py",
            "evaluation/isolate/sources.py",
            *(
                p.relative_to(ROOT).as_posix()
                for directory in ("examples/dispatch", "examples/selection")
                for p in sorted((ROOT / directory).rglob("*"))
                if p.is_file()
                and (p.suffix == ".rs" or p.name in ("Cargo.toml", "README.md"))
                and "target" not in p.parts
            ),
            "compiler/graph.rs",
            "compiler/owners.rs",
            "compiler/build.sh",
            "compiler/launcher.rs",
            "compiler/portable.sh",
            "compiler/probe.py",
            "scripts/test_driver.sh",
            "scripts/test_project_driver.sh",
            "compiler/aggregate.py",
            "releases/v0.5.0/owners.json",
            "releases/v0.5.0/timing.json",
            "LICENSE-MIT",
            "LICENSE-APACHE",
            "src/web/OFL.txt",
            "evaluation/verify.py",
            "evaluation/conditional_records.py",
            "evaluation/project_owners.py",
            "evaluation/owner_events.py",
            "evaluation/profile.py",
            "examples/feature-loss/plan.json",
            "evaluation/feature_repair.py",
            "evaluation/query_graph.py",
            "evaluation/check_records.py",
            "evaluation/observations.py",
            "evaluation/replay.py",
            "evaluation/certificate.py",
            "evaluation/family_sets.py",
            "examples/pulse/plan.json",
            "examples/dial/plan.json",
            "evaluation/results/dependencies/report.json",
            "evaluation/results/dependencies/providers.json",
            *(
                p.relative_to(ROOT).as_posix()
                for p in sorted(
                    (ROOT / "evaluation/results/dependencies/query-graphs").glob("*.json")
                )
            ),
        ]:
            expected = (ROOT / f).read_bytes()
            if f.endswith(".md"):
                # Packaged guides link to this exact source revision when a
                # reference is deliberately outside the extracted archive.
                from package import resolve_links

                members = {item.name[len(prefix) :] for item in entries}
                expected = resolve_links(f, expected.decode(), members, commit, root=ROOT).encode()
            require(archive.extractfile(prefix + f).read() == expected, f"stale file {f}")
    print("Verified", host, commit, digest(path))


def demo(path, commit):
    with tempfile.TemporaryDirectory(prefix="branchline-example-") as tmp:
        extract(path, Path(tmp))
        root = Path(tmp) / (PREFIX + "-demo")
        source_commit(root / "commit.txt", commit)
        runs = verify_reports(root)
        release_studies.demo_results(root)
        require(
            read(root / "history.json")["schema"] == "branchline-history/1",
            "missing revision history",
        )
        html = (root / "queries.html").read_text()
        require(
            html.count("</script>") == 2
            and ".innerHTML" not in html
            and "default-src 'none'" in html,
            "expected a self-contained trace viewer",
        )
        viewer = json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])
        fixture = ROOT / "evaluation/results/dependencies"
        report = read(fixture / "report.json")
        require(
            viewer["schema"] == "branchline-trace/1"
            and viewer["view"]["run"] == 2
            and viewer["view"]["node"] == 296
            and viewer["view"]["queries"] == report["family"]["queries"]
            and [b["run"] for b in viewer["batches"]]
            == [r["id"] for r in report["runs"] if r.get("query_graph")],
            "missing or substituted trace example",
        )
        for b in viewer["batches"]:
            graph = read(fixture / "query-graphs" / (str(b["run"]) + ".json"))
            require(
                b["nodes"] == graph["nodes"] and b["roots"] == graph["roots"], "altered demo graph"
            )
        require(
            runs["report"]["audits"] == 120
            and runs["report"]["witnesses"] == 1
            and runs["dial"]["comparisons"] == dict(retained=1, regressed=1)
            and (root / "dial/witnesses/0000/repair.patch").is_file(),
            "incomplete example",
        )
    print("Verified", path.name)


def check_diagnoses(folder, commit):
    import diagnoses

    with tempfile.TemporaryDirectory(prefix="bl-locked-") as t:
        extract(folder / f"{PREFIX}-diagnoses.zip", Path(t))
        diagnoses.verify(Path(t) / diagnoses.NAME, commit)


def check_edits(folder, commit):
    # Isolate the two unrelated modules named verify. Only the trusted
    # repository verifier runs. No archive code is executed or imported.
    subprocess.run(
        [
            sys.executable,
            "-B",
            ROOT / "evaluation/isolate/gallery.py",
            "verify",
            folder / f"{PREFIX}-edits.zip",
            commit,
        ],
        timeout=180,
        check=True,
    )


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
    registry_cases(folder / f"{PREFIX}-cases.zip", commit)
    check_diagnoses(folder, commit)
    check_edits(folder, commit)
    return sums


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    classes = p.add_subparsers(dest="mode", required=True)
    bundle = classes.add_parser("bundle")
    bundle.add_argument("commit")
    bundle.add_argument("folder", type=Path)
    bundle.add_argument("host", choices=HOSTS)
    preview = classes.add_parser("cli")
    preview.add_argument("commit")
    preview.add_argument("folder", type=Path)
    preview.add_argument("host", choices=HOSTS)
    single = classes.add_parser("evidence")
    single.add_argument("kind", choices=KINDS)
    single.add_argument("commit")
    single.add_argument("archive", type=Path)
    all_files = classes.add_parser("release")
    all_files.add_argument("commit")
    all_files.add_argument("folder", type=Path)
    all_files.add_argument("--write", action="store_true", help="create a new checksum file")
    args = p.parse_args()
    if args.mode == "bundle":
        binaries(args.folder / f"{PREFIX}-{args.host}.tar.gz", args.host, args.commit)
        if args.host == "x86_64-unknown-linux-gnu":
            demo(args.folder / f"{PREFIX}-demo.zip", args.commit)
            registry_cases(args.folder / f"{PREFIX}-cases.zip", args.commit)
            check_diagnoses(args.folder, args.commit)
            check_edits(args.folder, args.commit)
    elif args.mode == "cli":
        binaries(args.folder / f"{PREFIX}-cli-{args.host}.tar.gz", args.host, args.commit, cli=True)
    elif args.mode == "evidence":
        evidence(args.kind, args.archive, args.commit)
    else:
        manifest = inventory(args.folder, args.commit)
        if args.write:
            with (args.folder / "SHA256SUMS").open("x") as f:
                f.write(manifest)
        else:
            require((args.folder / "SHA256SUMS").is_file(), "missing checksum file")
        print("Verified", len(ASSETS), "release assets and checksum inventory")
