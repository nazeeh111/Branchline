#!/usr/bin/env python3
"""Replay exact archived controls, binding client features and --extern to target artifacts."""

import argparse
import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from build import cargo, container, digest
from control_inputs import expected, inputs, validate_edges
from other_causes import CASES
from registry import IMAGE, notice
from resolve import HOST, require, write
from snapshot import ARCHIVES, unpack


def arguments(stderr, package):
    rows = []
    path = "/input/vendor/" + package + "/"
    for line in stderr.splitlines():
        if path not in line or "--crate-name " not in line:
            continue
        command = re.fullmatch(r"\s*Running `(.*)`", line)
        if command is None:
            continue
        args = shlex.split(command[1])
        if not any(s.startswith(path) and s.endswith(".rs") for s in args):
            continue
        if "--target" in args and args[args.index("--target") + 1] == HOST:
            rows.append(args)
    require(len(rows) == 1, f"found {len(rows)} compiler commands for {package}")
    args = rows[0]
    features = sorted(
        json.loads(v.removeprefix("feature="))
        for k, v in zip(args, args[1:])
        if k == "--cfg" and v.startswith("feature=")
    )
    extern = [v.split("=", 1)[1] for k, v in zip(args, args[1:]) if k == "--extern" and "=" in v]
    return features, extern


def bound(stderr, source, dependency, artifacts):
    flags, paths = arguments(stderr, source)
    (metadata,) = [p for p in paths if p in artifacts[dependency][0]]
    (dest,) = [p for p in artifacts[dependency][0] if p.endswith(".rmeta")]
    require(dest == metadata and dest.startswith(f"/tmp/target/{HOST}/"), "different target unit")
    return flags, Path(metadata).name, Path(dest).name


def collect(base, case, label, reference):
    client = case["client"] + "-" + case["version"]
    api = case["releases"][int(label != "before")]
    lock = digest(base / label / "Cargo.lock")
    require(lock == reference["lock"], "different lock")
    p = subprocess.run(
        [
            *container(base, label),
            IMAGE,
            "cargo",
            "check",
            "--lib",
            # A second -v also mixes build-script text into the Cargo JSON stream.
            "-v",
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
    finished = []
    diagnostics = []
    artifacts = {}
    for line in p.stdout.splitlines():
        item = json.loads(line)
        if item["reason"] == "build-finished":
            finished.append(item["success"])
        if item["reason"] == "compiler-message" and item["message"]["level"] == "error":
            require(
                item["manifest_path"] == "/input/vendor/" + client + "/Cargo.toml"
                and "lib" in item["target"]["kind"],
                "compiler failure outside selected client",
            )
            msg = item["message"]
            for span in msg["spans"]:
                if span["is_primary"]:
                    site = Path(span["file_name"])
                    if site.is_absolute():
                        site = site.relative_to(Path(item["manifest_path"]).parent)
                    diagnostics.append(
                        dict(
                            code=(msg.get("code") or {}).get("code"),
                            message=msg["message"][:200],
                            file=site.as_posix(),
                            line=span["line_start"],
                            column=span["column_start"],
                            label=span.get("label"),
                        )
                    )
        if item["reason"] != "compiler-artifact" or "lib" not in item["target"]["kind"]:
            continue
        name = Path(item["manifest_path"]).parent.name
        if name not in reference["libraries"] or not any(
            f.startswith(f"/tmp/target/{HOST}/") for f in item["filenames"]
        ):
            continue
        require(
            name not in artifacts and sorted(item["features"]) == reference["libraries"][name],
            "ambiguous or changed target library",
        )
        artifacts[name] = item["filenames"], sorted(item["features"])
    require(
        p.returncode == reference["exit"]
        and finished == [p.returncode == 0]
        and sorted(diagnostics, key=lambda d: json.dumps(d, sort_keys=True)) == reference["errors"]
        and artifacts.keys() == reference["libraries"].keys(),
        f"changed build in {label} {p.returncode} {p.stderr[-300:]}",
    )
    flags, extern, artifact = bound(p.stderr, client, api, artifacts)
    result = dict(
        client=client,
        api=api,
        features=flags,
        api_features=artifacts[api][1],
        extern=extern,
        artifact=artifact,
        status=reference["status"],
        lock=lock,
    )
    if case["id"] == "ghapi" and label != "before":
        api_features, link, dest = bound(p.stderr, api, "reqwest-0.13.1", artifacts)
        require(api_features == artifacts[api][1], "ireq flags differ")
        result.update(
            reexport=link, reqwest_artifact=dest, reqwest_features=artifacts["reqwest-0.13.1"][1]
        )
    notice("CompilerEdge", [case["id"], label, result])
    return result


def run(name, base, output):
    source, studies = ARCHIVES["controls"]
    unpack(base, only="explanation-" + name, source=source, studies=studies)
    case = expected(name)
    data = inputs(base, name)
    vendor = base / "vendor"
    vendor.mkdir()
    for key in data["checks"]:
        cargo(
            base / key,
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
    trials = {k: collect(base, case, k, v) for k, v in data["checks"].items()}
    n = validate_edges(data, case, trials)
    output.mkdir(parents=True)
    write(output / "compiler-edges.json", trials)
    print("Verified", n, "target compiler invocations for", name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    with tempfile.TemporaryDirectory(prefix="feature-controls-") as t:
        run(args.case, Path(t).resolve() / "input", args.output)
