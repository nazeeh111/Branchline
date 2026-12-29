#!/usr/bin/env python3
"""Separate client migrations from flag repairs using locked upgrades and small API probes."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from build import cargo, container, digest
from catalog import DATA, read
from other_causes import check, packages
from registry import IMAGE, notice
from resolve import HOST, require, write

SPECS = {
    "pavex_session_memory_store": dict(
        version="0.1.79",
        checksum="62d13da55b81f8bafe0838dc40d9a0c06c0cca8bb324a0170e1f0bf7987fdc61",
        upstream=["pavex", "pavex_session"],
        code="E0308",
        code_old="pub fn field(kit: pavex_session::SessionKit) -> Option<pavex::blueprint::constructor::Constructor> { kit.session_config }\n",
        code_new="pub fn field(kit: pavex_session::SessionKit) -> Option<pavex::blueprint::config::ConfigType> { kit.session_config }\n",
    ),
    "rasi-mio": dict(
        version="0.2.3",
        checksum="289a038294a60b855dd6b00c712074b3506c3b27fd4bf1b6f20eea12885e270e",
        upstream=["rasi"],
        code="E0405",
        code_old="pub fn register<T: rasi::fs::FileSystemDriver>() {}\n",
        code_new="pub fn register<T: rasi::fs::syscall::Driver>() {}\n",
    ),
}
PROBES = (
    ("original", "before", "code_old"),
    ("broken", "after", "code_old"),
    ("adapted", "after", "code_new"),
    ("reverted", "after", "code_old"),
)


def probe(base, phase, expected):
    proc = subprocess.run(
        [
            *container(base, phase),
            IMAGE,
            "cargo",
            "check",
            "--locked",
            "--offline",
            "--target",
            HOST,
            "--lib",
            "--message-format=json",
        ],
        timeout=900,
        capture_output=True,
        text=True,
    )
    finished = []
    diagnostics = []
    root = False
    for line in proc.stdout.splitlines():
        item = json.loads(line)
        if item["reason"] == "build-finished":
            finished.append(item["success"])
        if (
            item["reason"] == "compiler-artifact"
            and item["manifest_path"] == f"/input/{phase}/Cargo.toml"
        ):
            root = True
        if item["reason"] != "compiler-message" or item["message"]["level"] != "error":
            continue
        require(
            item["manifest_path"] == f"/input/{phase}/Cargo.toml"
            and "lib" in item["target"]["kind"],
            "failure outside the API probe",
        )
        d = item["message"]
        for span in d["spans"]:
            if span["is_primary"]:
                diagnostics.append(
                    [
                        d["code"]["code"],
                        d["message"],
                        span["line_start"],
                        span["column_start"],
                        span.get("label"),
                    ]
                )
    require(
        (proc.returncode, finished, root)
        == ((101, [False], False) if expected else (0, [True], True))
        and [d[0] for d in diagnostics] == ([expected] if expected else [])
        and "signal:" not in proc.stderr
        and "internal compiler error" not in proc.stderr,
        f"unexpected API trial {phase} {diagnostics[:2]} {proc.stderr[-220:]}",
    )
    return dict(exit=proc.returncode, errors=diagnostics)


def run(name, base, out):
    spec = SPECS[name]
    data = read(DATA)
    (case,) = [v for v in data["cases"] if v["id"] == name]
    for entry in case["projects"]:
        if entry["name"] not in ("before", "after"):
            continue
        path = base / entry["name"]
        (path / "src").mkdir(parents=True)
        (path / "src/lib.rs").touch()
        (path / "Cargo.toml").write_text(entry["manifest"])
        (path / "Cargo.lock").write_text(
            "[[package]]".join(data["blocks"][i] for i in entry["lock"])
        )
    shutil.copytree(base / "after", base / "successor")
    shutil.copytree(base / "after", base / "withdraw")
    text = (base / "after/Cargo.toml").read_text()
    require(text.count('="=' + case["version"] + '"') == 1, "incorrect initial client")
    (base / "successor/Cargo.toml").write_text(
        text.replace('="=' + case["version"] + '"', '="=' + spec["version"] + '"')
    )
    cargo(base / "successor", "tree", "--edges", "normal", "--depth", "1")
    old = packages(base / "after/Cargo.lock")
    new = packages(base / "successor/Cargo.lock")
    require(new[name, spec["version"]] == spec["checksum"], "wrong client release")
    for dep in spec["upstream"]:
        require(
            [(k, v) for k, v in new.items() if k[0] == dep]
            == [(k, v) for k, v in old.items() if k[0] == dep]
            and any(k[0] == dep for k in old),
            "client migration changed upgraded API",
        )
    delta = dict(added=sorted(set(new) - set(old)), removed=sorted(set(old) - set(new)))
    notice("Migration", [name, delta])
    for phase, side, body in PROBES:
        p = base / phase
        (p / "src").mkdir(parents=True)
        pins = packages(base / side / "Cargo.lock")
        deps = ""
        for api in spec["upstream"]:
            (version,) = [v for (k, v) in pins if k == api]
            deps += f'{api}="={version}"\n'
        (p / "Cargo.toml").write_text(
            '[workspace]\n[package]\nname="projection"\nversion="0.0.0"\nedition="2021"\npublish=false\n[dependencies]\n'
            + deps
        )
        (p / "src/lib.rs").write_text(spec[body])
        shutil.copyfile(base / side / "Cargo.lock", p / "Cargo.lock")
        cargo(p, "tree", "--depth", "1")
        require(
            packages(p / "Cargo.lock").items() <= pins.items(), "extra dependencies in the probe"
        )
    vendor = base / "vendor"
    vendor.mkdir()
    clients = ("before", "after", "successor", "withdraw")
    for phase in clients[:3]:
        cargo(
            base / phase,
            "vendor",
            "--quiet",
            "--locked",
            "--versioned-dirs",
            "--no-delete",
            str(vendor),
        )
    (base / ".cargo").mkdir()
    (base / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="vendor"\n'
    )
    records = {}
    for phase in clients:
        client = name + "-" + (spec["version"] if phase == "successor" else case["version"])
        rec = check(base, phase, client, case["releases"][int(phase != "before")], "")
        notice("Client", [phase, client, rec["status"], len(rec["errors"])])
        records[phase] = rec
    require(
        [records[p]["status"] for p in clients] == ["pass", "fail", "pass", "fail"]
        and records["after"] == records["withdraw"],
        "failed successor test",
    )
    for phase, _, k in PROBES:
        records[phase] = probe(
            base, phase, spec["code"] if phase in ("broken", "reverted") else None
        )
        notice("Probe", [name, phase, records[phase]])
    require(records["broken"] == records["reverted"], "probe did not reproduce")
    for phase in records:
        shutil.copytree(base / phase, out / phase)
        records[phase]["lock"] = digest(out / phase / "Cargo.lock")
    write(out / "summary.json", dict(image=IMAGE, name=name, changes=delta, records=records))


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("case", choices=SPECS)
        parser.add_argument("output", type=Path)
        args = parser.parse_args()
        os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
        args.output.mkdir(parents=True)
        with tempfile.TemporaryDirectory(prefix="bl-migrate-") as t:
            run(args.case, Path(t).resolve(), args.output)
    except Exception as exc:
        notice("Incomplete", str(exc)[:870])
        raise
