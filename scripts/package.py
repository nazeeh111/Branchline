#!/usr/bin/env python3
"""Package the two release binaries and a network-free example for this host."""

import argparse
import gzip
import io
import subprocess
import tarfile
import tomllib
from pathlib import Path


def read(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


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
        "LICENSE-APACHE",
        "LICENSE-MIT",
        "docs/plans.md",
        "docs/design.md",
        "docs/frontier.md",
        "docs/upstream.md",
        "src/web/OFL.txt",
        "SECURITY.md",
        "compiler/build.sh",
        "compiler/driver.rs",
        "compiler/README.md",
    ).splitlines()
    for path in tracked:
        if Path(path).is_symlink():
            raise ValueError("unexpected symlink")
        payload[path] = Path(path).read_bytes()
    payload["BUILD.txt"] = (revision + "\n" + rustc + "\n" + read("cargo", "-Vv") + "\n").encode()
    payload["START.md"] = f"""# Branchline {version}

You need Rust and Cargo on your PATH. Start inside this extracted directory.
The bundled example needs no network. Exit 1 is expected because one release
candidate breaks three supported configurations.

```sh
export PATH="$PWD/bin:$PATH"
branchline check examples/pulse/plan.json --out demo
branchline frontier demo
branchline explain demo narrow recorder host compact metrics
cargo branchline --version
```

Open `demo/report.html` in a browser, or inspect `demo/summary.md`.
Read [the input contract](docs/plans.md) before checking your own builds.
Cargo can execute build scripts and procedural macros. Use trusted projects.
The optional nightly driver is built separately with its pinned compiler.
Run `bash compiler/build.sh` after installing the components in [the driver guide](compiler/README.md).
The verification scripts and historical data are available in the linked source repository.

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
