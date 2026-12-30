#!/usr/bin/env python3
"""Build an offline Cargo registry with two interfering failures and a moving private crate."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path


def require(value, why):
    if not value:
        raise ValueError(why)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def publish(base, name, revision=0, extra="", code=""):
    version = f"1.0.{revision}"
    target = base / "registry" / (name + "-" + version)
    (target / "src").mkdir(parents=True)
    manifest = f'[package]\nname="{name}"\nversion="{version}"\nedition="2021"\n' + extra
    (target / "Cargo.toml").write_text(manifest)
    (target / "src/lib.rs").write_text(code)
    files = {p: digest((target / p).read_bytes()) for p in ["Cargo.toml", "src/lib.rs"]}
    # This is a private test-only Cargo directory source. No public registry is read.
    metadata = {"package": digest(json.dumps(files).encode()), "files": files}
    (target / ".cargo-checksum.json").write_text(json.dumps(metadata))


def setup(root):
    home = root / "local cargo"
    home.mkdir(parents=True)
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="fixture"\n[source.fixture]\ndirectory='
        + json.dumps(str(root / "registry"))
        + "\n"
    )
    env = dict(
        os.environ,
        CARGO_HOME=str(home),
        CARGO_NET_OFFLINE="true",
        CARGO_TARGET_DIR=str(root / "output"),
        CARGO_BUILD_JOBS="2",
        CARGO_INCREMENTAL="0",
        CARGO_PROFILE_DEV_DEBUG="0",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
    )
    publish(
        root,
        "gate",
        extra="[features]\nleft=[]\nright=[]\nrestore=[]\nstrict=[]\n",
        code="""#[cfg(any(feature="left", feature="right", feature="restore"))]
pub fn read() {}
#[cfg(not(all(feature="restore",feature="strict")))]
pub fn write() {}
""",
    )
    # Both requests below would make gate::read compile, but they merely
    # mask the lost flag by depending on a separate package's behavior.
    publish(
        root,
        "accidental",
        extra='[features]\nread=["gate/left"]\ngate=["gate/right"]\n[dependencies]\ngate="1"\n',
    )
    publish(
        root,
        "reader",
        extra="""[features]
pin=["gate/left"]
[dependencies]
accidental="1"
alpha="1"
beta="1"
gamma="1"
omega="1"
gate="1"
""",
        code="pub fn read() { gate::read() }\npub fn write() { gate::write() }\n",
    )
    for rev, stage in enumerate(["original", "latest"]):
        publish(root, "leaf", rev)
        for name, flag in zip(
            ["alpha", "beta", "gamma", "omega"], ["left", "right", "restore", "strict"], strict=True
        ):
            enabled = [flag] if (name in ("alpha", "beta")) != bool(rev) else []
            deps = '[dependencies]\ngate={version="1",features=' + json.dumps(enabled) + "}\n"
            if name == "alpha":
                deps += f'leaf="=1.0.{rev}"\n'
            publish(root, name, rev, extra=deps)
        package = root / stage
        (package / "src").mkdir(parents=True)
        (package / "src/lib.rs").touch()
        (package / "Cargo.toml").write_text(
            '[workspace]\n[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n'
            '[dependencies]\nreader="=1.0.0"\n'
        )
        subprocess.run(
            ["cargo", "generate-lockfile", "--offline"], cwd=package, env=env, check=True
        )
    return env


def run(binary, root, env, label, status, *args):
    out = root / label
    proc = subprocess.run(
        [
            str(binary),
            "diagnose",
            str(root / "original/Cargo.lock"),
            str(root / "latest"),
            "--out",
            str(out),
            *args,
        ],
        cwd=root,
        env=env,
        timeout=1100,
        text=True,
        capture_output=True,
    )
    print(proc.stdout, flush=True)
    require(
        proc.returncode == status,
        f"exit {proc.returncode} instead of {status}: {proc.stderr[-1800:]}",
    )
    doc = json.loads((out / "diagnosis.json").read_text())
    require(doc["exit"] == status, "wrong report exit")
    return doc


def check(binary, root, env):
    snapshot = {
        p: p.read_bytes()
        for project in ("original", "latest")
        for p in (root / project).rglob("*")
        if p.is_file()
    }
    # A global lock is unrelated to the projection. Exercise both a valid
    # projection and an unavailable feature that makes resolution fail.
    lock = root / "unrelated" / "Cargo.lock"
    lock.parent.mkdir()
    saved = (root / "original/Cargo.lock").read_bytes()
    lock.write_bytes(saved)
    config = Path(env["CARGO_HOME"]) / "config.toml"
    config.write_text(
        config.read_text() + "\n[resolver]\nlockfile-path=" + json.dumps(str(lock)) + "\n"
    )
    run(binary, root, env, "invalid", 3, "--features", "absent")
    require(lock.read_bytes() == saved, "failed projection overwrote the global lock")
    answer = run(binary, root, env, "analysis with spaces", 1, "--audit")
    require(lock.read_bytes() == saved, "projection overwrote the global lock")
    space = answer["coverage"]
    require(space["names"] == ["alpha", "beta", "gamma", "omega"], "incorrect changed frontiers")
    require(
        [p["name"] for p in answer["groups"][0]["after"]] == ["alpha", "leaf"], "lost co-upgrade"
    )
    require(space["minimal_failures"] == [3, 12], "missed a failing combination")
    require(set(space["minimal_rollbacks"]) == {7, 9, 10}, "wrong minimal rollback destinations")
    require(space["unresolved"]["count"] == 0 and len(answer["trials"]) == 16, "missing checks")
    for row in answer["trials"]:
        n = row["mask"]
        failed = (n & 3 == 3 and not n & 4) or n & 12 == 12
        require(
            row["status"] == ("fail" if failed else "pass") and row["paired"],
            "wrong client verdict",
        )
        lock = tomllib.loads(
            (root / "analysis with spaces" / row["project"] / "Cargo.lock").read_text()
        )
        for pkg in lock["package"]:
            name = pkg["name"]
            if name == "leaf":
                name = "alpha"
            if name in space["names"]:
                revision = int(bool(n & 1 << space["names"].index(name)))
                require(pkg["version"] == f"1.0.{revision}", "graph drift")

    def subset(label, *flags):
        out = root / label
        status = subprocess.run(
            [
                binary,
                "diagnose",
                root / "original",
                root / "analysis with spaces/cases/0003",
                "--client",
                "reader",
                "--out",
                out,
                *flags,
            ],
            env=env,
            cwd=root,
            timeout=300,
        ).returncode
        require(status == 1, "lost requested feature in a smaller comparison")
        return json.loads((out / "diagnosis.json").read_text())

    controlled = subset("repair")
    require(
        all(
            a["request"]["package"] != "accidental" for a in controlled["investigation"]["attempts"]
        ),
        "bare name match nominated an incidental dependency",
    )
    proof = controlled["investigation"]["repair"]
    require(
        proof["request"]["package"] == "gate"
        and proof["request"]["features"] in [["left"], ["restore"], ["right"]]
        and proof["baseline"]["status"] == "pass"
        and proof["updated"]["status"] == "pass"
        and proof["withdrawal"]["status"] == "fail",
        "wrong intervention",
    )
    require(
        subset("no repair", "--repair-budget", "0")["investigation"] is None, "ignored repair limit"
    )
    short = run(binary, root, env, "limited", 1, "--budget", "2")["coverage"]
    require(
        short["unresolved"]["count"] == 14
        and not short["minimal_failures"]
        and short["possible_failures"] == [15]
        and not short["minimal_rollbacks"],
        "partial run overstated minimality",
    )
    zero = run(binary, root, env, "none", 3, "--budget", "0")["coverage"]
    require(zero["unresolved"]["count"] == 16 and zero["next"] == 0, "empty budget mislabelled")
    override = run(binary, root, env, "changed", 1, "--features", "pin", "--client", "reader@1.0.0")
    require(
        override["coverage"]["minimal_failures"] == [12],
        "explicit feature did not mask the first failure",
    )
    require(
        all(p.read_bytes() == data for p, data in snapshot.items()), "modified original checkout"
    )
    print(
        "Both non-monotonic failures, all three rollback choices and incomplete searches checked."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="branchline offline ") as temp:
        base = Path(temp).resolve()
        check(opts.binary.resolve(), base, setup(base))
