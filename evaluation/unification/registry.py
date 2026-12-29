#!/usr/bin/env python3
"""Reproduce selected feature losses with ordinary registry dependencies and no patches."""

import argparse
import json
import os
import re
import shutil
import tempfile
import tomllib
from pathlib import Path

from build import PHASES, cargo, digest, parse, run
from resolve import HERE, HOST, candidates, identity, require, write

AFFECTED = (1, 4, 5, 23, 29)
NEXT = json.loads((HERE / "successors.json").read_text())
CRATES = "registry+https://github.com/rust-lang/crates.io-index"
IMAGE = "rust@sha256:365468470075493dc4583f47387001854321c5a8583ea9604b297e67f01c5a4f"


def notice(label, payload):
    detail = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).replace("%", "%25")
    print(f"::notice title={label}::{detail}", flush=True)


def release(phase):
    return "before" if phase == "before" else "after"


def make_manifest(row, phase, serde=None):
    api, client = row[release(phase)], row["client"]
    pin = 'version="=' + api["version"] + '"'
    extra = ""
    if phase == "request":
        require(serde and re.fullmatch(r"\d+\.\d+\.\d+", serde), "invalid serde version")
        extra = 'serde={version="=' + serde + '",default-features=false,features=["derive"]}\n'
    return f"""[package]
name="branchline_probe"
version="0.0.0"
edition="2021"
publish=false

[workspace]

[dependencies]
{client["package"]}="={client["version"]}"
{api["package"]}={{{pin},default-features=false}}
{extra}"""


def lockfile(file, row, phase):
    data = tomllib.loads(file.read_text())
    require(set(data) == {"version", "package"}, "unexpected lockfile sections")
    packages = data["package"]
    roots = [r for r in packages if "source" not in r]
    require(len(roots) == 1 and roots[0]["name"] == "branchline_probe", "unexpected local sources")
    registry = {}
    for r in packages:
        if "source" in r:
            key = (r["name"], r["version"])
            require(key not in registry and r["source"] == CRATES, "unexpected source")
            require(re.fullmatch("[a-f0-9]{64}", r["checksum"]), "missing registry checksum")
            registry[key] = r["checksum"]
    for key in ("client", release(phase)):
        r = row[key]
        require(registry.get((r["package"], r["version"])) == r["sha256"], "changed release")
    versions = [v for (name, v) in registry if name == "serde"]
    require(len(versions) == 1, "expected a unique serde version")
    return versions[0], registry


def tree(root, row, phase, serde):
    output = cargo(
        root,
        "tree",
        "--offline",
        "--locked",
        "--target",
        HOST,
        "--prefix",
        "depth",
        "--edges",
        "normal",
        "--no-dedupe",
        "--depth",
        "2",
        "--format",
        "{p}|{f}",
    )
    # Only follow the client's direct normal edges. The featureless root pin alone
    # would otherwise appear to prove a dependency which might be inactive.
    names = {
        f"{r['package']} v{r['version']}": k
        for k, r in (("client", row["client"]), ("api", row[release(phase)]))
    }
    names[f"serde v{serde}"] = "serde"
    active, result = False, {}
    for line in output.splitlines():
        name, sep, flags = line.rpartition("|")
        require(sep and name, "incomplete Cargo tree")
        role = names.get(name[1:])
        if name[0] == "1":
            active = role == "client"
        if active and role is not None:
            require(
                role not in result and name[0] == ("1" if role == "client" else "2"),
                "ambiguous edge",
            )
            result[role] = sorted(filter(None, flags.split(",")))
    require(set(result) == {"client", "api", "serde"}, "missing active edge")
    return result


def source(folder):
    package = tomllib.loads((folder / "Cargo.toml").read_text())
    info = folder / ".cargo_vcs_info.json"
    vcs = json.loads(info.read_text()) if info.exists() else {}
    repo = package["package"].get("repository")
    if repo and not re.fullmatch(r"https://[A-Za-z0-9_./-]{1,180}", repo):
        repo = None
    sha = vcs.get("git", {}).get("sha1")
    require(sha is None or re.fullmatch("[a-f0-9]{40}", sha), "bad VCS data")
    dependencies = package.get("dependencies", {})
    return dict(
        repository=repo,
        commit=sha,
        manifest=digest(folder / "Cargo.toml"),
        edges={
            k: dependencies[k]
            for k in ("config", "serde", "serde_derive", "serde_with", "json5")
            if k in dependencies
        },
    )


def prepare(base, row, phases, locks):
    vendor = base / "vendor"
    vendor.mkdir()
    inputs = {}
    for phase in phases:
        path = base / phase
        (path / "src").mkdir(parents=True)
        (path / "src/lib.rs").write_bytes(b"")
        text = make_manifest(row, phase, inputs.get("after", (None,))[0])
        (path / "Cargo.toml").write_text(text)
        lock = path / "Cargo.lock"
        if locks:
            shutil.copyfile(locks / phase / lock.name, lock)
        elif phase in ("request", "withdraw"):
            shutil.copyfile(base / "after" / lock.name, lock)
            if phase == "request":
                cargo(path, "tree", "--edges", "normal", "--depth", "2")
        else:
            cargo(path, "generate-lockfile")
        inputs[phase] = lockfile(lock, row, phase)
        if phase != "withdraw":
            cargo(
                path,
                "vendor",
                "--quiet",
                "--locked",
                "--versioned-dirs",
                "--no-delete",
                str(vendor),
            )
    if "request" in phases:
        require(inputs["request"] == inputs["after"], "repair changed unrelated package inputs")
        require(
            (base / "after/Cargo.lock").read_bytes() == (base / "withdraw/Cargo.lock").read_bytes(),
            "withdrawn lock drift",
        )
    require(inputs["before"][0] == inputs["after"][0], "serde version changed")
    (base / ".cargo").mkdir()
    (base / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="vendor"\n'
    )
    return inputs


def compare(data, successor):
    for phase, r in data.items():
        if r["verdict"] == "unknown":
            return "unknown"
        for key, flags in r["tree"].items():
            if key in r["artifacts"] and flags != r["artifacts"][key]:
                return "inconsistent-unit"
        if ("derive" in r["tree"]["serde"]) != (successor or phase in ("before", "request")):
            return "different-features"
    if data["before"]["tree"]["client"] != data["after"]["tree"]["client"]:
        return "different-client"
    if successor:
        return "passes-both" if all(r["verdict"] == "pass" for r in data.values()) else "failed"
    if data["after"] != data["withdraw"]:
        return "inconsistent"
    if any(data["request"]["tree"][k] != data["after"]["tree"][k] for k in ("client", "api")):
        return "different-control"
    if tuple(data[s]["verdict"] for s in PHASES) == ("pass", "fail", "pass", "fail"):
        return "reproduced"
    return "other"


def check(n, successor, dest, locks):
    row = candidates()[n]
    if successor:
        row["client"] = NEXT[str(n)]
    client = identity(row["client"])
    dest = dest / client
    dest.mkdir()
    phases = ("before", "after") if successor else PHASES
    with tempfile.TemporaryDirectory(prefix="bl-public-") as temp:
        base = Path(temp).resolve()
        inputs = prepare(base, row, phases, locks / client if locks else None)
        meta = {}
        for k in ("client", "before", "after"):
            name = identity(row[k])
            meta[name] = source(base / "vendor" / name)
            notice("Published", [name, meta[name]])
        data = {}
        for phase in phases:
            version = inputs[phase][0]
            root = base / phase
            graph = tree(root, row, phase, version)
            shutil.copytree(root, dest / phase)
            result = run(IMAGE, base, phase)
            record = parse(result, row, phase, version, directory="vendor")
            record["tree"] = graph
            record["lock"] = digest(root / "Cargo.lock")
            data[phase] = record
            notice(
                "Check",
                [
                    client,
                    phase,
                    record["verdict"],
                    graph,
                    record["diagnostics"][:1],
                    record.get("detail", ""),
                ],
            )
        old, new = [set(inputs[p][1]) for p in ("before", "after")]
        state = compare(data, successor)
        changes = dict(removed=sorted(old - new), added=sorted(new - old))
        write(
            dest / "record.json",
            dict(
                index=n,
                client=client,
                successor=successor,
                state=state,
                metadata=meta,
                changes=changes,
                results=data,
            ),
        )
        notice("Registry", [client, state, changes])
        return [client, state]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--case", type=int, choices=AFFECTED, required=True)
    p.add_argument("--locks", type=Path, help="Use previously recorded root lockfiles")
    args = p.parse_args()
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    require(cargo(HERE, "-V").startswith("cargo 1.94.0 "), "use Cargo 1.94.0")
    args.output.mkdir(parents=True)
    rows = [check(args.case, False, args.output, args.locks)]
    if str(args.case) in NEXT:
        rows.append(check(args.case, True, args.output, args.locks))
    write(args.output / "summary.json", dict(cases=rows, image=IMAGE))
    require(
        rows[0][1] == "reproduced" and all(r[1] == "passes-both" for r in rows[1:]),
        "registry observations differ from the path trial or successor expectation",
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notice("Incomplete", str(exc)[:850])
        raise
