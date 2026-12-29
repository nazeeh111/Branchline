#!/usr/bin/env python3
"""Use published versions to test four failures that survived the shared-feature search."""

import argparse
import itertools
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

from build import cargo, container, digest
from catalog import DATA, read
from registry import CRATES, IMAGE, notice
from resolve import HOST, require, write

CASES = {
    "cairo-lang-casm": ("cairo-lang-utils", "2.5.0", ["serde", "parity-scale-codec", "schemars"]),
    "ghapi": ("reqwest", "0.13.1", ["form"]),
    "pavex_session_memory_store": ("time", "", ["serde"]),
    "rasi-mio": ("rasi", "0.2.3", ["task-futures"]),
}
SYMBOL = {
    "cairo-lang-casm": r"(?:struct|type) BigIntAsHex",
    "ghapi": r"(?:pub use reqwest|pub fn form<|pub fn form\()",
    "pavex_session_memory_store": r"pub (?:session_)?config\s*: Option<(?:Constructor|ConfigType)>",
    "rasi-mio": r"pub (?:unsafe )?trait (?:FileSystemDriver|FSDFile|NetworkDriver|TimerDriver|FileSystem|FileDriver|Network|Timer)\b",
}


def subset(flags):
    return [list(xs) for n in range(len(flags) + 1) for xs in itertools.combinations(flags, n)]


def packages(path):
    doc = tomllib.loads(path.read_text())
    keys = {
        (r["name"], r["version"]): r["checksum"]
        for r in doc["package"]
        if r.get("source") == CRATES
    }
    require(
        len(keys) + 1 == len(doc["package"]) and set(doc) == {"version", "package"},
        "non-registry input",
    )
    return keys


def evidence(root, case, client, api, op):
    names = [client, *api]
    if case == "ghapi":
        names.extend(["reqwest-0.12.28", "reqwest-0.13.1"])
    for name in names:
        dest = root / "vendor" / name
        info = dest / ".cargo_vcs_info.json"
        vcs = read(info) if info.exists() else {}
        pkg = tomllib.loads((dest / "Cargo.toml").read_text())["package"]
        matches = []
        for source in sorted((dest / "src").rglob("*.rs")):
            lines = source.read_text().splitlines()
            for i, line in enumerate(lines):
                if re.search(SYMBOL[case], line):
                    attrs = [
                        a.strip()[:125]
                        for a in lines[max(0, i - 6) : i]
                        if a.strip().startswith("#[")
                    ]
                    matches.append(
                        [source.relative_to(dest).as_posix(), i + 1, attrs[-4:], line.strip()[:160]]
                    )
                    if len(matches) >= 6:
                        break
            if len(matches) >= 6:
                break
        data = dict(
            repository=pkg.get("repository"),
            vcs=vcs,
            manifest=digest(dest / "Cargo.toml"),
            sites=matches,
        )
        write(op / (name + ".json"), data)
        notice(
            "Source", [name, vcs.get("git", {}).get("sha1"), vcs.get("path_in_vcs"), matches[:2]]
        )


def check(base, label, client, api, extra):
    proc = subprocess.run(
        [
            *container(base, label),
            IMAGE,
            "cargo",
            "check",
            "--lib",
            "--message-format=json",
            "--offline",
            "--locked",
            "--target",
            HOST,
        ],
        capture_output=True,
        text=True,
        timeout=900,
    )
    statuses = []
    errors = []
    built = {}
    for raw in proc.stdout.splitlines():
        m = json.loads(raw)
        if m["reason"] == "build-finished":
            statuses.append(m["success"])
        if m["reason"] == "compiler-artifact" and "lib" in m["target"]["kind"]:
            unit = Path(m["manifest_path"]).parent.name
            if unit in (client, api, extra, label) and any(
                p.startswith(f"/tmp/target/{HOST}/") for p in m["filenames"]
            ):
                require(unit not in built, "ambiguous target artifact")
                built[unit] = sorted(m["features"])
        if m["reason"] != "compiler-message" or m["message"]["level"] != "error":
            continue
        d = m["message"]
        require(
            m["manifest_path"] == f"/input/vendor/{client}/Cargo.toml"
            and "lib" in m["target"]["kind"],
            f"failure outside client {m['target']['name']} {d['message'][:115]}",
        )
        for s in d["spans"]:
            if s["is_primary"]:
                name = Path(s["file_name"])
                if name.is_absolute():
                    name = name.relative_to(Path(m["manifest_path"]).parent)
                errors.append(
                    dict(
                        code=(d.get("code") or {}).get("code"),
                        file=name.as_posix(),
                        line=s["line_start"],
                        column=s["column_start"],
                        message=d["message"][:200],
                        label=s.get("label"),
                    )
                )
    require(
        api in built
        and "signal:" not in proc.stderr
        and "internal compiler error" not in proc.stderr,
        f"missing dependency or abnormal exit in {label}: {proc.stderr[-240:]}",
    )
    if (
        proc.returncode == 0
        and statuses == [True]
        and not errors
        and client in built
        and label in built
    ):
        status = "pass"
    elif proc.returncode == 101 and statuses == [False] and errors and client not in built:
        status = "fail"
    else:
        raise ValueError(f"incomplete build in {label}: {proc.stderr[-280:]}")
    return dict(
        status=status,
        exit=proc.returncode,
        errors=sorted(errors, key=lambda d: json.dumps(d, sort_keys=True)),
        libraries={k: v for k, v in built.items() if k != label},
    )


def run(name, base, output):
    data = read(DATA)
    (case,) = [c for c in data["cases"] if c["id"] == name]
    client = name + "-" + case["version"]
    dependency, version, flags = CASES[name]
    for p in case["projects"]:
        path = base / p["name"]
        (path / "src").mkdir(parents=True)
        (path / "src/lib.rs").touch()
        (path / "Cargo.toml").write_text(p["manifest"])
        (path / "Cargo.lock").write_text("[[package]]".join(data["blocks"][i] for i in p["lock"]))
    original = packages(base / "after/Cargo.lock")
    if not version:
        (version,) = [v for k, v in original if k == dependency]
    require((dependency, version) in original, "wrong intervention package")
    extra = dependency + "-" + version
    vendor = base / "vendor"
    vendor.mkdir()
    controls = {"before": [], "after": []}
    for i, features in enumerate(subset(flags)[1:]):
        label = f"request-{i}"
        controls[label] = features
        path = base / label
        shutil.copytree(base / "after", path)
        with (path / "Cargo.toml").open("a") as f:
            print(
                dependency
                + '={version="='
                + version
                + '",default-features=false,features='
                + json.dumps(features)
                + "}",
                file=f,
            )
        cargo(path, "tree", "--edges", "normal", "--depth", "1")
        current = packages(path / "Cargo.lock")
        require(original.items() <= current.items(), "changed an existing locked package")
    for key in controls:
        cargo(
            base / key,
            "vendor",
            "--quiet",
            "--locked",
            "--versioned-dirs",
            "--no-delete",
            str(vendor),
        )
    controls["withdraw"] = []
    shutil.copytree(base / "after", base / "withdraw")
    (base / ".cargo").mkdir()
    (base / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="vendor"\n'
    )
    evidence(base, name, client, case["releases"], output)
    results = {}
    for key, features in controls.items():
        target = base / key
        observed = check(base, key, client, case["releases"][int(key != "before")], extra)
        if features:
            require(set(features) <= set(observed["libraries"][extra]), "request not compiled")
        results[key] = dict(features=features, lock=digest(target / "Cargo.lock"), **observed)
        shutil.copytree(target, output / key)
        notice(
            "Result",
            [
                name,
                key,
                features,
                observed["status"],
                len(observed["errors"]),
                [d["message"][:100] for d in observed["errors"][:1]],
            ],
        )
    require(
        results["before"]["status"] == "pass"
        and results["after"]["status"] == "fail"
        and results["after"] == results["withdraw"],
        "baseline or withdrawal drift",
    )
    write(
        output / "summary.json",
        dict(client=client, intervention=extra, image=IMAGE, checks=results),
    )


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("case", choices=CASES)
        parser.add_argument("output", type=Path)
        args = parser.parse_args()
        os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
        args.output.mkdir(parents=True)
        with tempfile.TemporaryDirectory(prefix="bl-explanation-") as t:
            run(args.case, Path(t).resolve(), args.output)
    except Exception as exc:
        notice("Incomplete", str(exc)[:840])
        raise
