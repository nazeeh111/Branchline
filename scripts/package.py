#!/usr/bin/env python3
"""Package the two release binaries and a network-free example for this host."""

import argparse
import gzip
import io
import posixpath
import re
import subprocess
import tarfile
import tomllib
from pathlib import Path


def read(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


def resolve_links(path, doc, tracked, revision, *, root=Path(".")):
    """Keep bundled links local. Send other references to this exact source revision."""

    def replace(match):
        target = match[1]
        if target.startswith(("#", "https://", "http://", "mailto:")):
            return match[0]
        name, _, anchor = target.partition("#")
        full = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
        if full in tracked:
            return match[0]
        if full.startswith("../") or not (root / full).exists():
            raise ValueError(f"unresolved documentation link: {path} -> {target}")
        kind = "tree" if (root / full).is_dir() else "blob"
        url = f"https://github.com/nazeeh111/Branchline/{kind}/{revision}/{full}"
        return "](" + url + ("#" + anchor if anchor else "") + ")"

    return re.sub(r"\]\(([^)\s]+)\)", replace, doc)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, default=Path("target/release"))
    parser.add_argument("--driver-dir", type=Path, default=Path("target/portable"))
    parser.add_argument("--out", type=Path, default=Path("dist"))
    parser.add_argument(
        "--cli-only",
        action="store_true",
        help="Build a native CLI preview without the optional nightly extension",
    )
    args = parser.parse_args()
    version = tomllib.loads(Path("Cargo.toml").read_text())["package"]["version"]

    rustc = read("rustc", "-vV")
    triple = next(line.split(": ")[1] for line in rustc.splitlines() if line.startswith("host: "))
    tools = rustc + "\n" + read("cargo", "-Vv")
    payload = {}
    revision = read("git", "rev-parse", "HEAD")
    name = f"branchline-{version}-" + ("cli-" if args.cli_only else "") + triple
    args.out.mkdir(exist_ok=True, parents=True)
    dest = args.out / (name + ".tar.gz")
    for binary in ["branchline", "cargo-branchline"]:
        path = args.bin_dir / binary
        if (
            path.is_symlink()
            or not path.is_file()
            or read(path, "--version") != "branchline " + version
        ):
            raise ValueError("missing or mismatched native CLI binary")
        payload["bin/" + binary] = path.read_bytes()
    if not args.cli_only:
        for name_in_archive in ("bin/branchline-driver", "libexec/branchline-rustc"):
            path = args.driver_dir / name_in_archive
            if path.is_symlink() or not path.is_file():
                raise ValueError("run bash compiler/portable.sh target/portable for this host")
            payload[name_in_archive] = path.read_bytes()
    tracked = read(
        "git",
        "ls-files",
        "--",
        "examples/pulse",
        "examples/dial",
        "examples/dispatch",
        "examples/selection",
        "docs/dispatch.md",
        "evaluation/isolate/dispatch_verify.py",
        "evaluation/isolate/dispatch_runtime.py",
        "evaluation/isolate/compare.rs",
        "evaluation/isolate/priority",
        "docs/isolate.md",
        "docs/preflight.md",
        "evaluation/isolate/preflight.py",
        "evaluation/isolate/project_evidence.py",
        "evaluation/isolate/migration_evidence.py",
        "compiler/CONDITIONAL.md",
        "compiler/inputs.rs",
        "compiler/test_inputs.py",
        "evaluation/isolate/verify.py",
        "evaluation/isolate/sources.py",
        "examples/feature-loss",
        "evaluation/results/dependencies",
        "LICENSE-APACHE",
        "LICENSE-MIT",
        "docs/plans.md",
        "docs/diagnose.md",
        "docs/workspace-patches.md",
        "evaluation/diagnose/verify_locked.py",
        "examples/duo-auth",
        "docs/feature-repairs.md",
        "docs/design.md",
        "docs/frontier.md",
        "docs/upstream.md",
        "docs/query-graph.md",
        "src/web/OFL.txt",
        "SECURITY.md",
        "compiler/build.sh",
        "compiler/launcher.rs",
        "compiler/portable.sh",
        "compiler/probe.py",
        "scripts/test_driver.sh",
        "scripts/test_project_driver.sh",
        "compiler/driver.rs",
        "compiler/dispatch.rs",
        "compiler/graph.rs",
        "compiler/owners.rs",
        "compiler/README.md",
        "compiler/SCHEDULING.md",
        "compiler/aggregate.py",
        "releases/v0.5.0/owners.json",
        "releases/v0.5.0/timing.json",
        "evaluation/verify.py",
        "evaluation/conditional_records.py",
        "evaluation/project_owners.py",
        "evaluation/owner_events.py",
        "evaluation/profile.py",
        "evaluation/feature_repair.py",
        "evaluation/query_graph.py",
        "evaluation/observations.py",
        "evaluation/check_records.py",
        "evaluation/replay.py",
        "evaluation/family_sets.py",
        "evaluation/certificate.py",
    ).splitlines()
    for path in tracked:
        if Path(path).is_symlink():
            raise ValueError("unexpected symlink")
        data = Path(path).read_bytes()
        if path.endswith(".md"):
            data = resolve_links(path, data.decode(), tracked, revision).encode()
        payload[path] = data
    payload["BUILD.txt"] = (revision + "\n" + tools + "\n").encode()
    payload["START.md"] = f"""# Branchline {version}

You need Rust and Cargo on your PATH. Start inside this extracted directory.
The bundled example needs no network. Exit 1 is expected because one release
candidate breaks three supported configurations.

```sh
export PATH="$PWD/bin:$PATH"
branchline check examples/pulse/plan.json --out demo
branchline frontier demo
branchline suite demo --plans selected
branchline history demo
branchline explain demo narrow recorder host compact metrics
cargo branchline --version
```

Open `demo/report.html` in a browser, or inspect `demo/summary.md`.
Read [the input contract](docs/plans.md) before checking your own builds.
Cargo can execute build scripts and procedural macros. Use trusted projects.
The optional compiler extension is already built. Keep `bin` and `libexec`
together. Use the pinned Rust nightly for that extension only.
The standalone verifier needs Python 3.12 or newer. A repair replay also needs Git.
Run `python3 evaluation/verify.py demo --replay-edits` to verify the bundled example.

## Check a complete downstream library

The display compiles by default. Enabling its panel breaks method lookup.
The release comparison exits 1 even after the rollback checks succeed.

```sh
cargo branchline preflight examples/dial/original examples/dial/candidate \\
  --downstream examples/dial/display --vary panel --migrate --out preflight
python3 -B evaluation/isolate/preflight.py preflight --replay
```

Open `preflight/index.html` to inspect the affected caller, the reduced Rust
example, the joint rollback and a tested downstream migration. See [the release guide](docs/preflight.md) to
check your own projects or discover callers from source.

## Catch an upgrade that still compiles

[Compare four alternatives](docs/dispatch.md) with the pinned nightly extension.
Each build passes. Branchline exits 1 because the client silently changes methods.

```sh
export RUSTUP_TOOLCHAIN=nightly-2026-03-05
branchline dispatch examples/selection/up-{0, 1, 2, 3} --downstream examples/selection/display \\
  --vary hot,cold --support '!(hot && cold)' --migrate --out selected-calls
python3 -B evaluation/isolate/dispatch_verify.py selected-calls --driver bin/branchline-driver
```

## Isolate a breaking source edit

The following example checks a client with a hidden regression. Exit 1 is expected.

```sh
branchline isolate examples/dispatch/before examples/dispatch/after \\
  --probe 'let _: String = api::Packet.to_string();' \\
  --vary fast,rescue --audit --patch --out edits
python3 -B evaluation/isolate/verify.py edits --dispatch --replay
```

Open `edits/index.html`. See [the source guide](docs/isolate.md) to replay an
existing witness, split a file into edits, or test a rollback on your own release.

## Diagnose a lockfile update

In a trusted Git project with Cargo 1.97 or later, run `branchline diagnose`
to compare the current Cargo.lock to HEAD. Inspect the resulting `index.html`.
Add `--patch --audit` to test dependency changes on private workspace copies.
[Review what a verified patch covers](docs/workspace-patches.md) or
[read about controls and two-file mode](docs/diagnose.md).

## Inspect a downstream failure

Run these commands outside the Branchline checkout. Exporting never builds packages or contacts a registry.

```sh
branchline reproduce
branchline reproduce bombay-grid --out joint
branchline reproduce wayland-client --out wayland
```

The exported READMEs give the compiler versions, commands and expected failures.
The Cargo projects use empty Rust sources and public dependencies. Review the
inputs before building. A network connection or a populated Cargo cache is needed.

## Follow a real Rust compiler query

```sh
branchline trace evaluation/results/dependencies 2 296
branchline trace evaluation/results/dependencies 2 296 --html queries.html
```

Open `queries.html` to navigate the recorded compiler dependencies. The example
uses the same source as the demo and an earlier, instrumented run. Reading a
saved trace works without nightly. Capturing new traces requires the pinned driver.

## Capture new query results

Install the minimal nightly runtime once. Set the toolchain for the subshell only.
With `--audit`, Branchline also checks all 36 builds individually using ordinary Cargo.

```sh
rustup toolchain install nightly-2026-03-05 --profile minimal
(
  export RUSTUP_TOOLCHAIN=nightly-2026-03-05
  branchline check examples/pulse/observed.json --driver bin/branchline-driver --family-cache \\
    --observe-types --trace-queries --audit --out typed
)
branchline values typed 0
branchline trace typed 0 --html results.html
```

All original builds pass. The slot expression changes from `u16` to `u8` on
four demands. Review the extra examples under `typed/witnesses`. The driver
checks the active compiler commit and host before loading its libraries.
[Build from source](compiler/README.md) if the binary is unsuitable for your system.

## Discover a consumer and check a patch offline

```sh
branchline init --baseline examples/dial/original --candidate examples/dial/candidate --downstream examples/dial/display --powerset --out inputs
branchline check inputs/plan.json --attribute --repair --out dial
python3 evaluation/verify.py dial --replay-edits
```

Exit 1 from the check means the display feature regressed. Open `dial/report.html`
and review `dial/witnesses/0000/repair.patch`. No patch is applied to source files.
The public historical data and experiment scripts live in the repository.

[Source, evaluation and full documentation](https://github.com/nazeeh111/Branchline/tree/{revision})
""".encode()
    if args.cli_only:
        intro = payload["START.md"].decode().split("## Follow a real Rust compiler query")[0]
        intro = intro.replace(
            "The optional compiler extension is already built. Keep `bin` and `libexec`\ntogether. Use the pinned Rust nightly for that extension only.",
            "This preview contains the two native command-line tools. Rustc dependency files support source isolation on ordinary Cargo. The optional nightly driver requires a separate build. See [the compiler guide](compiler/README.md).",
        )
        if "already built" in intro:
            raise ValueError("CLI-only instructions mention a bundled driver")
        payload["START.md"] = intro.encode()
    with dest.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        with tarfile.open(mode="w", fileobj=gz, format=tarfile.PAX_FORMAT) as archive:
            for path, data in sorted(payload.items()):
                info = tarfile.TarInfo(name + "/" + path)
                info.size = len(data)
                info.mode = 0o755 if path.startswith(("bin/", "libexec/")) else 0o644
                archive.addfile(info, io.BytesIO(data))
    print(dest)


if __name__ == "__main__":
    main()
