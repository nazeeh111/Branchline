#!/usr/bin/env python3
"""Rebuild the CLI's portable registry-only projects from archived evidence."""

import argparse
import json
import re
import tempfile
import tomllib
from pathlib import Path

from historical_index import PINS
from registry import CRATES, lockfile
from resolve import HERE, HOST, candidates, identity, require
from snapshot import ARCHIVES, unpack
from survey import inventory

DATA = HERE.parents[1] / "src/cases.json"


def read(path):
    return json.loads(path.read_text())


def registry_lock(text, client, api):
    # These two unchanged, checked releases were local patches during search.
    # Use their published checksums and let stock Cargo reject an invalid graph.
    require(text.count("[[package]]") >= 3, "missing package entries")
    for pkg in (client, api):
        old = f'[[package]]\nname = "{pkg["package"]}"\nversion = "{pkg["version"]}"\n'
        require(text.count(old) == 1, "ambiguous registry package")
        text = text.replace(old, old + f'source = "{CRATES}"\nchecksum = "{pkg["sha256"]}"\n')
    data = tomllib.loads(text)
    require(
        set(data) == {"version", "package"}
        and data["version"] in (3, 4)
        and [(p["name"], p["version"]) for p in data["package"] if "source" not in p]
        == [("branchline_subject", "0.0.0")],
        "unexpected local dependency",
    )
    for p in data["package"]:
        if "source" in p:
            require(
                p["source"] == CRATES and re.fullmatch(r"[a-f0-9]{64}", p["checksum"]),
                "unexpected package source",
            )
    return text


def cases(history, checks, controls, migrations):
    # Six reproductions at verified publication boundaries. Keep the 2024
    # negative control and the four-version cross separate from affected clients.
    for api, indices, toolchain in (
        ("config", [1, 4, 5], "1.89.0"),
        ("serde_with", [23, 29, 2976], "1.76.0"),
        ("url", [23], "1.92.0"),
    ):
        for i in indices:
            row = inventory()[0][i] if i == 2976 else candidates()[i]
            if api == "url":
                for side in ("before", "after"):
                    row[side] = PINS[api][side]["crate"]
            client = row["client"]
            root = history / ("dated-2976" if i == 2976 else "dated-" + api) / identity(client)
            data = read(root / "record.json")
            affected = data["state"] == "reproduced"
            require(
                affected == (i != 23 or api == "url") and data["toolchain"] == toolchain,
                "publication cases changed",
            )
            label = client["package"] if affected else "bombay-2024"
            project = dict(
                id=label,
                client=client["package"],
                version=client["version"],
                compiler=toolchain,
                target="host",
                kind="publication" if affected else "control",
                releases=[identity(row[side]) for side in ("before", "after")],
                projects={},
            )
            for side in ("before", "after", "request") if affected else ("before", "after"):
                folder = root / side
                lockfile(folder / "Cargo.lock", row, side)
                rec = data["results"][side]
                require(
                    rec["verdict"] == ("fail" if side == "after" and affected else "pass"),
                    "different publication verdict",
                )
                project["projects"]["restored" if side == "request" else side] = (
                    (folder / "Cargo.toml").read_text(),
                    (folder / "Cargo.lock").read_text(),
                    rec["diagnostics"] if rec["verdict"] == "fail" else [],
                )
            yield project
    matrix = history / "interaction"
    group = dict(
        id="bombay-grid",
        client="bombay",
        version="0.0.4",
        compiler="1.92.0",
        target="host",
        kind="interaction",
        releases=["serde_with-3.6.0", "serde_with-3.6.1", "url-2.5.7", "url-2.5.8"],
        projects={},
    )
    for cell, rec in sorted(read(matrix / "summary.json")["cells"].items(), reverse=True):
        group["projects"][cell] = (
            (matrix / cell / "Cargo.toml").read_text(),
            (matrix / cell / "Cargo.lock").read_text(),
            rec["diagnostics"],
        )
    yield group
    rows, groups = inventory()
    for path in sorted(checks.glob("follow-*/*/reports/observed/report.json")):
        run = read(path)
        (w,) = run["comparisons"][0]["witnesses"]
        i = int(path.parents[2].name)
        row = rows[groups[i][0]]
        client = row["client"]
        name = client["package"]
        root = path.parent / w["path"]
        project = dict(
            id=name,
            client=name,
            version=client["version"],
            compiler="1.94.0",
            target=HOST,
            kind="indexed",
            releases=[identity(row[s]) for s in ("before", "after")],
            projects={},
        )
        members = {"before": w["before"], "after": w["after"]}
        if fix := w.get("feature_repair"):
            members["feature-after"] = fix["checks"][0]
            for n, rid in enumerate(fix["omissions"]):
                members[f"feature-minus-{n}"] = rid
        for k, rid in members.items():
            record = run["runs"][rid]
            folder = root / k
            api = row["before" if k == "before" else "after"]
            text = registry_lock((folder / "Cargo.lock").read_text(), client, api)
            manifest = f"""[workspace]
[package]
name="branchline_subject"
version="0.0.0"
edition="2021"
publish=false

[dependencies]
{name}="={client["version"]}"
"""
            label = k
            if request := record.get("feature_request"):
                package = request["package"]
                version = request["version"]
                flags = json.dumps(request["features"], separators=(",", ":"))
                manifest += (
                    f'{package}={{version="={version}",default-features=false,features={flags}}}\n'
                )
                if k == "feature-after":
                    label = "restored"
                else:
                    omitted = fix["request"]["features"][int(k.split("-")[-1])]
                    label = "without-" + omitted
            project["projects"][label] = (manifest, text, record["diagnostics"])
        if name in ("cairo-lang-casm", "ghapi"):
            evidence = controls / ("explanation-" + name)
            data = read(evidence / "summary.json")["checks"]
            requests = (
                {"restored": "request-0"}
                if name == "ghapi"
                else {
                    "restored": "request-5",
                    "without-schemars": "request-1",
                    "without-parity-scale-codec": "request-2",
                }
            )
            for label, probe in requests.items():
                dest = evidence / probe
                project["projects"][label] = (
                    (dest / "Cargo.toml").read_text(),
                    (dest / "Cargo.lock").read_text(),
                    data[probe]["errors"],
                )
        if name in ("rasi-mio", "pavex_session_memory_store"):
            dest = migrations / ("migration-" + name) / "successor"
            project["projects"]["successor"] = (
                (dest / "Cargo.toml").read_text(),
                (dest / "Cargo.lock").read_text(),
                [],
            )
        yield project


def build():
    blocks = {}
    catalog = []
    with tempfile.TemporaryDirectory(prefix="bl-catalog-") as path:
        folder = Path(path)
        for dataset in ("history", "checks", "controls", "migrations"):
            file, studies = ARCHIVES[dataset]
            unpack(folder / dataset, source=file, studies=studies)
        # Select only fixed known data paths, with a content pin. Never
        # execute or extract arbitrary archive members.
        import hashlib
        import lzma

        frozen = (HERE.parent / "diagnose/archive.json.xz").read_bytes()
        require(
            hashlib.sha256(frozen).hexdigest()
            == "654a23fde96ba8cd6dda1ad447f308230947c957d5d1ffadc611e2b70f834184",
            "different extended client archive",
        )
        data = json.loads(lzma.decompress(frozen, memlimit=64 * 1024 * 1024))
        root = folder / "history/dated-2976/duo-auth-0.0.1"
        root.mkdir(parents=True)
        start = "historical/dated-2976/duo-auth-0.0.1/"
        (root / "record.json").write_text(data[start + "record.json"])
        for phase, variant in [("before", "before"), ("after", "after"), ("request", "restored")]:
            dest = root / phase
            (dest / "src").mkdir(parents=True)
            for source in ("Cargo.toml", "Cargo.lock", "src/lib.rs"):
                contents = data[start + phase + "/" + source]
                require(
                    contents
                    == (HERE.parents[1] / "examples/duo-auth" / variant / source).read_text(),
                    "changed historical project",
                )
                (dest / source).write_text(contents)
        for case in cases(
            folder / "history", folder / "checks", folder / "controls", folder / "migrations"
        ):
            observations = []
            for name, (manifest, lock, errors) in case.pop("projects").items():
                doc = tomllib.loads(manifest)
                require(
                    set(doc) == {"workspace", "package", "dependencies"}
                    and doc["dependencies"][case["client"]]
                    == "="
                    + (
                        case["version"]
                        if name != "successor"
                        else {"rasi-mio": "0.2.3", "pavex_session_memory_store": "0.1.79"}[
                            case["id"]
                        ]
                    ),
                    "unexpected witness form",
                )
                if name != "restored" and not name.startswith("without-"):
                    require(len(doc["dependencies"]) == 1, "nonminimal base project")
                # Deduplicate complete literal package records, never individual
                # lines. Reconstruct each original lockfile byte for byte.
                pieces = lock.split("[[package]]")
                ids = [blocks.setdefault(s, len(blocks)) for s in pieces]
                require("[[package]]".join(pieces) == lock, "lockfile roundtrip")
                require(
                    not errors
                    or any(re.fullmatch("E[0-9]{4}", d.get("code") or "") for d in errors),
                    "no coded primary error",
                )
                diagnostic = None
                if errors:
                    d = next(d for d in errors if re.fullmatch("E[0-9]{4}", d.get("code") or ""))
                    diagnostic = dict(
                        code=d["code"],
                        file=Path(d["file"]).name,
                        line=d["line"],
                        column=d["column"],
                    )
                observations.append(
                    dict(name=name, manifest=manifest, lock=ids, diagnostic=diagnostic)
                )
            catalog.append(dict(**case, projects=observations))
    require(len(catalog) == len(set(r["id"] for r in catalog)) == 14, "unexpected case inventory")
    return dict(
        schema="branchline-examples/1",
        cases=sorted(catalog, key=lambda x: x["id"]),
        blocks=list(blocks),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--write", action="store_true", help="write to a new file")
    args = p.parse_args()
    result = build()
    data = json.dumps(result, indent=2, ensure_ascii=True) + "\n"
    if args.write:
        with DATA.open("x") as f:
            f.write(data)
    require(data == DATA.read_text(), "CLI case library drift")
    print(
        "Confirmed",
        len(result["cases"]),
        "cases and",
        sum(len(r["projects"]) for r in result["cases"]),
        "Cargo projects",
    )


if __name__ == "__main__":
    main()
