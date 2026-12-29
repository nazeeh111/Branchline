"""Independently validate a one-feature intervention and its withdrawal."""

import re
import tempfile
import tomllib
from pathlib import Path

from replay import check, paths, require, witness_dir


def coordinates(lock):
    doc = tomllib.loads(lock.read_text())
    require(set(doc) == {"version", "package"} and doc["version"] in (3, 4), "unexpected lock")
    return sorted(
        (p["name"], p["version"], p.get("source", ""), p.get("checksum", ""))
        for p in doc["package"]
    )


def selected(unit, request):
    entries = unit["project_features"]["normal"]
    keys = [e["package"] for e in entries]
    require(keys == sorted(set(keys)), "ambiguous registry package")
    relevant = [e for e in entries if e["package"] == request["package"]]
    require(
        len(relevant) == 1 and relevant[0]["version"] == request["version"],
        "missing or changed dependency",
    )
    names = relevant[0]["features"]
    require(sorted(set(names)) == names, "duplicate or unsorted feature flags")
    return request["feature"] in names


def wrapper(here, side, request):
    reference = here / side
    altered = here / ("feature-" + side)
    files = ("Cargo.toml", "Cargo.lock", "src/lib.rs")
    for folder in (reference, altered):
        require(
            folder.resolve().parent == here
            and not folder.is_symlink()
            and not (folder / "src").is_symlink()
            and all((folder / k).is_file() and not (folder / k).is_symlink() for k in files),
            "unsafe feature proof paths",
        )
    require(
        {p.name for p in altered.iterdir() if p.name != "target"}
        == {"Cargo.toml", "Cargo.lock", "src"}
        and {p.name for p in (altered / "src").iterdir()} == {"lib.rs"},
        "unexpected member of the augmented project",
    )
    require(
        (reference / "src/lib.rs").read_bytes() == (altered / "src/lib.rs").read_bytes() == b"",
        "the repair changed source",
    )
    before = tomllib.loads((reference / "Cargo.toml").read_text())
    require(
        set(before) == {"workspace", "package", "dependencies", "patch", "features"}
        and set(before["dependencies"]) == {"client"},
        "unexpected original wrapper",
    )
    before["dependencies"]["branchline_restore"] = {
        "package": request["package"],
        "version": "=" + request["version"],
        "features": [request["feature"]],
        "default-features": False,
    }
    require(
        tomllib.loads((altered / "Cargo.toml").read_text()) == before,
        "intervention did more than request the recorded feature",
    )
    packages = coordinates(reference / "Cargo.lock")
    require(
        coordinates(altered / "Cargo.lock") == packages, "feature repair changed a locked package"
    )
    matching = [p for p in packages if p[:2] == (request["package"], request["version"])]
    require(
        len(matching) == 1
        and matching[0][2] == "registry+https://github.com/rust-lang/crates.io-index"
        and re.fullmatch(r"[a-f0-9]{64}", matching[0][3]),
        "feature lacks a registry identity",
    )
    return altered


def verify(root, w, report, client, *, execute=False):
    proof = w["feature_repair"]
    request = proof["request"]
    runs = report["runs"]
    ids = proof["checks"]
    require(
        report["mode"]["repair"]
        and not w.get("repair")
        and not w.get("repair_note")
        and report["family"]["plan"]["consumers"][client].get("project")
        and set(proof) == {"request", "checks"}
        and set(request) == {"package", "feature", "version"}
        and all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_+.-]{0,127}", s) for s in request.values())
        and len(ids) == 3
        and all(type(i) is int for i in ids)
        and w["after"] < ids[0] < ids[1] < ids[2] < len(runs),
        "invalid feature proof identity",
    )
    a, b = runs[w["before"]], runs[w["after"]]
    require(
        selected(a, request)
        and not selected(b, request)
        and a["project_features"]["client"] == b["project_features"]["client"],
        "feature was not lost with unchanged client flags",
    )
    sequence = [
        (b, "feature-check", "pass"),
        (a, "feature-check", "pass"),
        (b, "feature-withdraw", "fail"),
    ]
    for i, (origin, role, status) in zip(ids, sequence, strict=True):
        step = runs[i]
        require(
            step["status"] == status
            and step["role"] == role
            and not step["wrapper"]
            and step["client"] == client
            and step["project_features"]["client"] == origin["project_features"]["client"]
            and all(
                step[k] == origin[k]
                for k in (
                    "revision",
                    "target",
                    "requested",
                    "resolved",
                    "local",
                    "items",
                    "dependency_edge",
                )
            )
            and selected(step, request) == (status == "pass")
            and (status == "pass" or w["diagnostic"] in step["diagnostics"]),
            "feature intervention changed inputs or produced the wrong verdict",
        )
    require(
        runs[ids[1]]["project_features"] == a["project_features"]
        and runs[ids[2]]["project_features"] == b["project_features"],
        "baseline or withdrawal control drift",
    )
    dest = witness_dir(root, w["path"])
    folders = [wrapper(dest, side, request) for side in ("after", "before")] + [dest / "after"]
    if not execute:
        return
    name = report["family"]["plan"]["package"]
    with tempfile.TemporaryDirectory(prefix="bl-feature-") as tmp:
        for i, folder in zip(ids, folders, strict=True):
            run = runs[i]
            api, subject = paths(folder, name)
            check(
                folder, run, run["target"], name, w["diagnostic"], Path(tmp) / str(i), api, subject
            )
