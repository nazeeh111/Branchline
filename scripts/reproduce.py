#!/usr/bin/env python3
"""Export and independently verify the ordinary Cargo project archive."""

import argparse
import hashlib
import json
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
DIRECTORY = "branchline-" + VERSION + "-cases"

GUIDE = """# Twelve observed release failures and their controls

Open [the offline explorer](index.html) to choose any of the 46 builds and copy its command.
Each directory contains an independent README with the compiler version and
ordinary Cargo commands. There are 46 projects, all with empty Rust library
sources and dependencies from crates.io. Neither Branchline nor a patched
compiler is needed. Fetching packages requires a registry connection or a
populated Cargo cache. Check these historical releases only in a trusted
or isolated environment. Cargo can execute build scripts and procedural macros.

## Start with the interaction

Open [bombay-grid](bombay-grid/README.md). Only the two upgrades together fail.
For the actual publication sequence, compare [February 2024](bombay-2024/README.md)
with [January 2026](bombay/README.md). The latter is the first of those two
observations where neither dependency requested Serde's derive feature.

## Reproduced with publication-day lockfiles

The [rate limiter](axum_rate_limiter/README.md), [Fireblocks configuration](fireblocks-config/README.md),
[Optify](optify/README.md), [utapi](utapi-rs/README.md), [Duo](duo-auth/README.md) and [Bombay](bombay/README.md)
use dependencies resolved from the original consecutive registry commits.
The restored examples add a single dependency feature request.

## Further controlled release pairs

- [Wayland client](wayland-client/README.md) and [server](wayland-server/README.md)
  illustrate cases where the minimal feature requests differ.
- The [Cairo](cairo-lang-casm/README.md) and [ghapi](ghapi/README.md) requests
  were found during separate follow-up experiments.
- [Pavex](pavex_session_memory_store/README.md) and [Rasi](rasi-mio/README.md)
  include tested client upgrades. Their successor lockfiles change other dependencies too.

These six comparisons pin the historical releases in later resolved graphs.
A compilation failure does not establish an upstream compatibility policy
violation or the impact on any individual deployment.
"""


def require(ok, why):
    if not ok:
        raise ValueError(why)


def load(path):
    return json.loads(path.read_text())


def verify(root, commit):
    catalog = load(ROOT / "src/cases.json")
    require(
        (root / "commit.txt").read_text() == commit + "\n"
        and (root / "README.md").read_text() == GUIDE,
        "wrong case guide or commit",
    )
    files = {"commit.txt", "README.md", "index.html"}
    html = (root / "index.html").read_text()
    embedded = json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])
    require(
        html.count("</script>") == 2
        and ".innerHTML" not in html
        and "default-src 'none'" in html
        and embedded
        == [
            dict(c, projects=[{k: v for k, v in p.items() if k != "lock"} for p in c["projects"]])
            for c in catalog["cases"]
        ],
        "different project data in the offline viewer",
    )
    total = 0
    broken = 0
    for case in catalog["cases"]:
        dest = root / case["id"]
        public = load(dest / "case.json")
        files.update([case["id"] + "/README.md", case["id"] + "/case.json"])
        commands = (dest / "README.md").read_text()
        require(
            public
            == dict(
                case,
                projects=[
                    {k: v for k, v in p.items() if k not in ("manifest", "lock")}
                    for p in case["projects"]
                ],
            ),
            "different diagnostic or case identity",
        )
        for p in case["projects"]:
            path = dest / p["name"]
            require(
                (path / "src/lib.rs").read_bytes() == b""
                and (path / "Cargo.toml").read_text() == p["manifest"]
                and (path / "Cargo.lock").read_text()
                == "[[package]]".join(catalog["blocks"][i] for i in p["lock"]),
                "unexpected exported project",
            )
            suffix = "" if case["target"] == "host" else " --target " + case["target"]
            command = (
                f"cargo +{case['compiler']} check --locked --lib --manifest-path {p['name']}/Cargo.toml"
                + suffix
            )
            require(commands.splitlines().count(command) == 1, "missing or repeated Cargo command")
            files.update(
                (path.relative_to(root) / f).as_posix()
                for f in ("Cargo.toml", "Cargo.lock", "src/lib.rs")
            )
            total += 1
            broken += p["diagnostic"] is not None
    require(total == 46 and broken == 17, "unexpected project or failure count")
    require(
        files == {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()},
        "incorrect archive file inventory",
    )
    print("Verified", total, "registry projects including", broken, "expected failures")


def package(binary, output, commit):
    with tempfile.TemporaryDirectory(prefix="branchline-cases-") as tmp:
        root = Path(tmp) / DIRECTORY
        root.mkdir()
        (root / "README.md").write_text(GUIDE)
        subprocess.run([binary, "reproduce", "--html", root / "index.html"], check=True)
        (root / "commit.txt").write_text(commit + "\n")
        for entry in load(ROOT / "src/cases.json")["cases"]:
            subprocess.run(
                [binary, "reproduce", entry["id"], "--out", root / entry["id"]],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        verify(root, commit)
        output.mkdir(parents=True, exist_ok=True)
        dest = output / (DIRECTORY + ".zip")
        with zipfile.ZipFile(dest, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(p for p in root.rglob("*") if p.is_file()):
                name = file.relative_to(root.parent).as_posix()
                item = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
                item.external_attr = 0o100644 << 16
                archive.writestr(
                    item, file.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
                )
        print(dest, hashlib.sha256(dest.read_bytes()).hexdigest())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", type=Path, default=ROOT / "target/release/branchline")
    p.add_argument("--out", type=Path, default=ROOT / "dist")
    args = p.parse_args()
    package(
        args.binary,
        args.out,
        subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
    )
