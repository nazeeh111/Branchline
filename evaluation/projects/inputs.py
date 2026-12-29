"""Immutable client, patch and registry inputs for the whole-project study."""

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fetch import materialize, tree
from verify import require

HERE = Path(__file__).resolve().parent
CASES = json.loads((HERE / "cases.json").read_text())
PACKAGES = json.loads((HERE / "packages.json").read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, data):
    with path.open("x") as f:
        print(json.dumps(data, indent=2, sort_keys=True), file=f)


def members(case):
    keys = [(case["client"], case["version"])]
    keys.extend((case["api"], version) for version in case["versions"])
    lookup = {(r["package"], r["version"]): r for r in PACKAGES["inputs"]}
    return [lookup[key] for key in keys]


def dependencies(case):
    # Only patched versions are available for the API. This also prevents
    # dependency selection from silently changing as crates.io grows.
    return [
        r
        for r in PACKAGES["dependencies"][case["cohort"]]
        if r["package"] not in (case["client"], case["api"])
    ]


def key(r):
    return r["package"] + "-" + r["version"]


def plan_for(case):
    client, *apis = members(case)
    project = dict(
        package=case["client"], path="../inputs/" + key(client), default_features=case["defaults"]
    )
    return dict(
        schema=1,
        package=case["api"],
        features=case["flags"],
        default_features=True,
        support="true",
        forward={},
        probes=[],
        targets=["host"],
        revisions=[dict(id="v" + r["version"], path="../inputs/" + key(r)) for r in apis],
        consumers=[dict(id=key(client), project=project, support="true", probes=[])],
    )


def source_hashes(work):
    def digest_tree(d):
        return hashlib.sha256(json.dumps(tree(d), sort_keys=True).encode()).hexdigest()

    return {
        folder: {p.name: digest_tree(p) for p in sorted((work / folder).iterdir())}
        for folder in ("inputs", "vendor")
    }


def prepare(work, case, cache, vendor):
    for r in members(case):
        materialize(r, cache, directory=work / "inputs")
    for r in dependencies(case):
        dest = work / "vendor" / key(r)
        if vendor is not None:
            # Developer-only smoke path. Verify Cargo's local file inventory
            # but keep it separate from checksum-verified archive trials.
            shutil.copytree(vendor / key(r), dest)
            data = json.loads((dest / ".cargo-checksum.json").read_text())
            files = tree(dest)
            del files[".cargo-checksum.json"]
            require(
                data == dict(files=files, package=r["sha256"]), f"changed vendor bytes at {key(r)}"
            )
        else:
            materialize(r, cache, directory=work / "vendor")
            write(dest / ".cargo-checksum.json", dict(files=tree(dest), package=r["sha256"]))
    home = work / "home"
    home.mkdir()
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with="locked"\n[source.locked]\ndirectory='
        + json.dumps(str(work / "vendor"))
        + "\n"
    )
    for var in (
        "RUSTFLAGS",
        "CARGO_BUILD_TARGET",
        "CARGO_BUILD_BUILD_DIR",
        "RUSTC",
        "CARGO_TARGET_DIR",
    ):
        os.environ.pop(var, None)
    os.environ.update(
        CARGO_HOME=str(home),
        CARGO_NET_OFFLINE="true",
        CARGO_TERM_COLOR="never",
        CARGO_TERM_VERBOSE="true",
        CARGO_INCREMENTAL="0",
        CARGO_PROFILE_DEV_DEBUG="0",
        CARGO_BUILD_JOBS="2",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
    )
    return source_hashes(work)
