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


def resolve_links(path, doc, tracked, revision):
    """Keep bundled links local. Send other references to this exact source revision."""

    def replace(match):
        target = match[1]
        if target.startswith(("#", "https://", "http://", "mailto:")):
            return match[0]
        name, _, anchor = target.partition("#")
        full = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
        if full in tracked:
            return match[0]
        if not Path(full).exists() or full.startswith("../"):
            raise ValueError(f"unresolved documentation link: {path} -> {target}")
        kind = "tree" if Path(full).is_dir() else "blob"
        url = f"https://github.com/nazeeh111/Branchline/{kind}/{revision}/{full}"
        return "](" + url + ("#" + anchor if anchor else "") + ")"

    return re.sub(r"\]\(([^)\s]+)\)", replace, doc)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, default=Path("target/release"))
    parser.add_argument("--out", type=Path, default=Path("dist"))
    args = parser.parse_args()
    version = tomllib.loads(Path("Cargo.toml").read_text())["package"]["version"]
    rustc = read("rustc", "-vV")
    triple = next(line.split(": ")[1] for line in rustc.splitlines() if line.startswith("host: "))
    revision = read("git", "rev-parse", "HEAD")
    name = f"branchline-{version}-{triple}"
    args.out.mkdir(exist_ok=True, parents=True)
    dest = args.out / (name + ".tar.gz")
    payload = {}
    for binary in ["branchline", "cargo-branchline"]:
        path = args.bin_dir / binary
        assert read(path, "--version") == "branchline " + version
        payload["bin/" + binary] = path.read_bytes()
    tracked = read(
        "git",
        "ls-files",
        "--",
        "examples/pulse",
        "examples/dial",
        "evaluation/results/dependencies",
        "LICENSE-APACHE",
        "LICENSE-MIT",
        "docs/plans.md",
        "docs/design.md",
        "docs/frontier.md",
        "docs/upstream.md",
        "docs/query-graph.md",
        "src/web/OFL.txt",
        "SECURITY.md",
        "compiler/build.sh",
        "compiler/driver.rs",
        "compiler/graph.rs",
        "compiler/owners.rs",
        "compiler/README.md",
        "evaluation/verify.py",
        "evaluation/project_owners.py",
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
    payload["BUILD.txt"] = (revision + "\n" + rustc + "\n" + read("cargo", "-Vv") + "\n").encode()
    payload["START.md"] = f"""# Branchline {version}

You need Rust and Cargo on your PATH. Start inside this extracted directory.
The bundled example needs no network. Exit 1 is expected because one release
candidate breaks three supported configurations.

```sh
export PATH="$PWD/bin:$PATH"
branchline check examples/pulse/plan.json --out demo
branchline frontier demo
branchline history demo
branchline explain demo narrow recorder host compact metrics
cargo branchline --version
```

Open `demo/report.html` in a browser, or inspect `demo/summary.md`.
Read [the input contract](docs/plans.md) before checking your own builds.
Cargo can execute build scripts and procedural macros. Use trusted projects.
The optional nightly driver is built separately with its pinned compiler.
Run `bash compiler/build.sh` after installing the components in [the driver guide](compiler/README.md).
The standalone verifier needs Python 3.12 or newer. A repair replay also needs Git.
Run `python3 evaluation/verify.py demo --replay-edits` to verify the bundled example.

## Follow a real Rust compiler query

```sh
branchline trace evaluation/results/dependencies 2 296
branchline trace evaluation/results/dependencies 2 296 --html queries.html
```

Open `queries.html` to navigate the recorded compiler dependencies. The example
uses the same source as the demo and an earlier, instrumented run. Reading a
saved trace works without nightly. Capturing new traces requires the pinned driver.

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
    with dest.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        with tarfile.open(mode="w", fileobj=gz, format=tarfile.PAX_FORMAT) as archive:
            for path, data in sorted(payload.items()):
                info = tarfile.TarInfo(name + "/" + path)
                info.size = len(data)
                info.mode = 0o755 if path.startswith("bin/") else 0o644
                archive.addfile(info, io.BytesIO(data))
    print(dest)


if __name__ == "__main__":
    main()
