"""Use a specific, already tested native Apple Silicon build when hosted capacity is unavailable."""

import hashlib
import io
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
PIN = json.loads((BASE / "releases/v0.5.0/apple.json").read_text())
HOST = "aarch64-apple-darwin"
NAME = "branchline-0.5.0-" + HOST
EXES = (
    "bin/branchline",
    "bin/cargo-branchline",
    "bin/branchline-driver",
    "libexec/branchline-rustc",
)


def require(ok, why):
    if not ok:
        raise ValueError(why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def api(path):
    return subprocess.check_output(
        ["gh", "api", "repos/" + PIN["repo"] + "/actions/" + path], timeout=120
    )


def obtain(dest):
    run = json.loads(api("runs/" + str(PIN["run"])))
    job = json.loads(api("jobs/" + str(PIN["job"])))
    spec = PIN["artifact"]
    record = json.loads(api("artifacts/" + str(spec["id"])))
    require(
        run["head_repository"]["full_name"] == PIN["repo"]
        and run["head_sha"] == PIN["commit"]
        and run["conclusion"] == "success"
        and run["path"] == PIN["workflow"]
        and job["run_id"] == PIN["run"]
        and job["head_sha"] == PIN["commit"]
        and job["conclusion"] == "success"
        and HOST in job["name"]
        and "macos-26" in job["labels"],
        "unexpected Apple compiler run",
    )
    required = {
        "Test, compile and package binaries",
        "Run both installed commands with no network and replay the packaged example",
        "Test the installed compiler extension against a fresh minimal runtime",
        "Inspect archive contents on the build host",
    }
    require(
        required <= {s["name"] for s in job["steps"] if s["conclusion"] == "success"},
        "missing original native tests",
    )
    require(
        record["workflow_run"]["id"] == PIN["run"] and all(record[k] == v for k, v in spec.items()),
        "wrong artifact",
    )
    data = api("artifacts/" + str(spec["id"]) + "/zip")
    require(
        len(data) == spec["size_in_bytes"] and "sha256:" + sha(data) == spec["digest"],
        "native ZIP digest mismatch",
    )
    with dest.open("xb") as f:
        f.write(data)


def native(path):
    # Trust only this pin, and require full identity of the binary inputs.
    # The command below rejects even a whitespace change to a Rust source.
    tree_paths = [
        "Cargo.lock",
        "Cargo.toml",
        "build.rs",
        "rust-toolchain",
        "rust-toolchain.toml",
        ".cargo",
        "src",
        "compiler/*.rs",
        "compiler/build.sh",
        "compiler/portable.sh",
    ]
    subprocess.run(
        ["git", "diff", "--exit-code", "--quiet", PIN["commit"], "HEAD", "--", *tree_paths],
        check=True,
    )
    subprocess.run(["git", "diff", "--exit-code", "--quiet", "HEAD", "--", *tree_paths], check=True)
    spec = PIN["artifact"]
    data = path.read_bytes()
    require(
        len(data) == spec["size_in_bytes"] and "sha256:" + sha(data) == spec["digest"],
        "native input changed",
    )
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        require(z.namelist() == [NAME + ".tar.gz"], "unexpected archive members")
        inner = z.read(NAME + ".tar.gz")
    with tarfile.open(fileobj=io.BytesIO(inner), mode="r:gz") as tar:
        entries = tar.getmembers()
        require(
            0 < len(entries) < 180
            and len({f.name for f in entries}) == len(entries)
            and sum(f.size for f in entries) < 80000000
            and all(f.isfile() for f in entries),
            "wrong native file inventory",
        )
        build = tar.extractfile(NAME + "/BUILD.txt").read().decode()
        require(
            build.splitlines()[0] == PIN["commit"]
            and f"host: {HOST}" in build
            and "rustc 1.94.0" in build,
            "wrong native build record",
        )
        files = {f: tar.extractfile(NAME + "/" + f).read() for f in EXES}
    for k, b in files.items():
        require(
            len(b) > 50000 and b[:8] == bytes.fromhex("cffaedfe0c000001"),
            "not a native arm64 binary: " + k,
        )
    receipt = dict(
        PIN, sha256={name: sha(content) for name, content in files.items()}, original_build=build
    )
    files["NATIVE-SOURCE.json"] = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    print(
        "Verified 4 original native arm64 executables",
        json.dumps(receipt["sha256"], sort_keys=True),
    )
    return files, build.split("\n", 1)[1].strip()


if __name__ == "__main__":
    out = Path(sys.argv[1])
    obtain(out)
    native(out)
