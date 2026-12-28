#!/usr/bin/env python3
"""Distinguish a dependency that fails to compile from a failing client expression."""

import json
import re
import shutil
import subprocess
from pathlib import Path

from dependencies import EVAL, identity
from replay import require
from study import sha

VERSIONS = ("0.11.17", "0.11.18", "0.11.19")
MODES = ("default", "std", "alloc", "bare")
SOURCE = "pub use wire::Bytes;\n"


def manifest(mode, companion):
    default = "true" if mode == "default" else "false"
    features = [mode] if mode in ("alloc", "std") else []
    text = (
        '[workspace]\n[package]\nname="edge_probe"\nversion="0.0.0"\nedition="2021"\n'
        '[lib]\npath="lib.rs"\n[dependencies]\n'
        f'wire={{path="../wire",package="serde_bytes",default-features={default},features={json.dumps(features)}}}\n'
    )
    if companion:
        text += f'serde_core={{version="1",default-features=false,features=["{companion}"]}}\n'
    return text


def build(root, env, mode, companion, seq):
    client = root / f"client-{seq}"
    client.mkdir()
    (client / "lib.rs").write_text(SOURCE)
    (client / "Cargo.toml").write_text(manifest(mode, companion))
    cargo = [
        "cargo",
        "check",
        "--offline",
        "--lib",
        "--message-format=json",
        "--target-dir",
        client / "target",
    ]
    proc = subprocess.run(cargo, cwd=client, env=env, text=True, capture_output=True, timeout=240)
    require(proc.returncode in (0, 101), f"unexpected Cargo exit {proc.returncode}")
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    wire = (root / "wire" / "Cargo.toml").resolve()
    artifacts = {}
    errors = []
    for event in events:
        if event["reason"] == "compiler-artifact" and "lib" in event["target"]["kind"]:
            name = event["target"]["name"]
            if name in ("edge_probe", "serde_bytes", "serde_core", "serde"):
                require(name not in artifacts, "ambiguous compilation")
                artifacts[name] = sorted(event["features"])
                if name == "serde_bytes":
                    require(Path(event["manifest_path"]).resolve() == wire, "wrong library")
        if event["reason"] == "compiler-message" and event["message"]["level"] == "error":
            m = event["message"]
            require(
                Path(event["manifest_path"]).resolve() == wire, "different source of compiler error"
            )
            errors.append(dict(code=(m.get("code") or {}).get("code"), message=m["message"]))
    require(
        "serde_core" in artifacts
        and any(
            e["reason"] == "build-finished" and e["success"] == (proc.returncode == 0)
            for e in events
        ),
        f"missing dependency evidence: {proc.stderr[-480:]}",
    )
    status = "pass" if proc.returncode == 0 else "upstream_error"
    require(
        (status == "pass") == ("edge_probe" in artifacts and "serde_bytes" in artifacts)
        and (status == "pass") == (not errors),
        "ambiguous verdict",
    )
    return dict(
        status=status,
        artifacts=artifacts,
        errors=errors,
        lock=sha(client / "Cargo.lock"),
        manifest=sha(wire),
    )


def run(root, versions, env):
    entries = {r["version"]: r for r in versions}
    rows = {}
    for v in VERSIONS:
        work = root / ("serde-" + v)
        work.mkdir()
        lib = work / "wire"
        shutil.copytree(EVAL / "corpus" / identity(entries[v]), lib)
        path = lib / "Cargo.toml"
        text = path.read_text()
        for mode in MODES:
            rows[v + "/" + mode] = build(work, env, mode, None, mode)
        if v == "0.11.18":
            for mode in ("std", "alloc"):
                # The exact same package version and Rust sources, one active edge changed.
                require(text.count(f'"serde/{mode}"') == 1, "missing forwarding edge")
                patched = text.replace(f'"serde/{mode}"', f'"serde_core/{mode}"')
                path.write_text(patched)
                rows[v + "/forward-" + mode] = build(work, env, mode, None, "forward-" + mode)
                path.write_text(text)
                rows[v + "/restore-" + mode] = build(work, env, mode, None, "restore-" + mode)
                rows[v + "/companion-" + mode] = build(work, env, mode, mode, "companion-" + mode)
        require(text == path.read_text(), "failed to restore the original manifest")
    for k, r in rows.items():
        print(
            "FEATURE_EDGE",
            k,
            r["status"],
            r["artifacts"]["serde_core"],
            [m["code"] for m in r["errors"]],
            flush=True,
        )
    return dict(client=SOURCE, library="serde_bytes", rows=rows)


def verify(data):
    rows = data["rows"]
    keys = {v + "/" + m for v in VERSIONS for m in MODES}
    keys.update(
        "0.11.18/" + why + "-" + mode
        for why in ("restore", "forward", "companion")
        for mode in ("std", "alloc")
    )
    require(
        data["client"] == SOURCE and data["library"] == "serde_bytes" and rows.keys() == keys,
        "incomplete experiment",
    )
    for key, r in rows.items():
        version, mode = key.split("/")
        expected = version == "0.11.18" and mode in (
            "default",
            "std",
            "alloc",
            "restore-std",
            "restore-alloc",
        )
        require(
            all(re.fullmatch("[a-f0-9]{64}", r[k]) for k in ("manifest", "lock")), "missing digest"
        )
        require(
            (r["status"] == "upstream_error") == expected
            and bool(r["errors"]) == expected
            and ("edge_probe" in r["artifacts"]) != expected,
            "unexpected feature verdict",
        )
        core = set(r["artifacts"]["serde_core"])
        if expected:
            require(
                "std" not in core
                and "alloc" not in core
                and any(m["code"] == "E0407" for m in r["errors"]),
                "missing upstream error",
            )
        if mode.startswith(("forward-", "companion-")):
            require(mode.split("-")[1] in core and r["status"] == "pass", "feature unavailable")
    for mode in ("std", "alloc"):
        key = "0.11.18/"
        before = rows[key + mode]
        edited = rows[key + "forward-" + mode]
        require(
            before == rows[key + "restore-" + mode]
            and before["manifest"] != edited["manifest"]
            and before["lock"] == edited["lock"],
            "control or lock drift",
        )
    return len(rows)
