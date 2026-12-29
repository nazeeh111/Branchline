"""Independently validate a feature intervention and its withdrawal."""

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
    return set(names)


def wrapper(here, side, request, filename):
    reference = here / side
    altered = here / filename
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
        "features": request["features"],
        "default-features": False,
    }
    require(
        tomllib.loads((altered / "Cargo.toml").read_text()) == before,
        "intervention did more than request the recorded feature",
    )
    packages = coordinates(reference / "Cargo.lock")
    restored = coordinates(altered / "Cargo.lock")
    baseline = coordinates(here / "before/Cargo.lock")
    source = "registry+https://github.com/rust-lang/crates.io-index"
    require(
        len(set(packages)) == len(packages)
        and len(set(restored)) == len(restored)
        and set(packages) <= set(restored) <= set(packages + baseline),
        "feature repair changed a locked package",
    )
    matching = [p for p in packages if p[:2] == (request["package"], request["version"])]
    new = set(restored) - set(packages)
    require(
        len(matching) == 1
        and all(p[2] == source and re.fullmatch(r"[a-f0-9]{64}", p[3]) for p in [*matching, *new]),
        "feature lacks a registry identity",
    )
    return altered, sorted(f"{k} {v}" for k, v, _, _ in new)


def verify(root, w, report, client, *, execute=False):
    proof = w["feature_repair"]
    request = proof["request"]
    runs = report["runs"]
    ids = proof["checks"]
    # Read the first single-feature research receipts as well as joint requests.
    legacy = set(request) == {"package", "feature", "version"}
    features = [request["feature"]] if legacy else request.get("features", [])
    omissions = proof.get("omissions", [])
    require(
        report["mode"]["repair"]
        and not w.get("repair")
        and not w.get("repair_note")
        and report["family"]["plan"]["consumers"][client].get("project")
        and set(proof)
        == ({"request", "checks"} if legacy else {"request", "checks", "omissions", "reactivated"})
        and (legacy or set(request) == {"package", "features", "version"})
        and isinstance(features, list)
        and 1 <= len(features) <= 8
        and features == sorted(set(features))
        and all(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_+.-]{0,127}", name)
            for name in (request["package"], request["version"], *features)
        )
        and len(ids) == 3
        and all(type(i) is int for i in ids + omissions)
        and w["after"] < ids[0] < ids[1] < ids[2] < len(runs)
        and len(omissions) == (0 if len(features) == 1 else len(features))
        and len(set(omissions + ids)) == len(omissions) + 3
        and all(w["after"] < i < ids[1] for i in omissions),
        "invalid feature proof identity",
    )
    a, b = runs[w["before"]], runs[w["after"]]
    require(
        set(features) <= selected(a, request)
        and set(features).isdisjoint(selected(b, request))
        and a["project_features"]["client"] == b["project_features"]["client"],
        "feature was not lost with unchanged client flags",
    )
    sequence = [
        (ids[0], b, "after", "feature-after", features),
        (ids[1], a, "before", "feature-before", features),
    ]
    for n, i in enumerate(omissions):
        sequence.append((i, b, "after", f"feature-minus-{n}", features[:n] + features[n + 1 :]))
    sequence.append((ids[2], b, "after", "after", []))
    dest = witness_dir(root, w["path"])
    replays = []
    for rid, origin, side, filename, flags in sequence:
        run = runs[rid]
        asking = bool(flags)
        passing = flags == features
        expected_request = dict(
            package=request["package"], version=request["version"], features=flags
        )
        require(
            run["status"] == ("pass" if passing else "fail")
            and run["role"] == ("feature-check" if asking else "feature-withdraw")
            and (legacy or run.get("feature_request") == (expected_request if asking else None))
            and not run["wrapper"]
            and run["client"] == client
            and run["project_features"]["client"] == origin["project_features"]["client"]
            and all(
                run[k] == origin[k]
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
            and selected(run, request).intersection(features) == set(flags)
            and (passing or bool(run["diagnostics"]))
            and (asking or w["diagnostic"] in run["diagnostics"]),
            "feature intervention changed inputs or produced the wrong verdict",
        )
        if asking:
            folder, added = wrapper(dest, side, expected_request, filename)
            if rid == ids[0]:
                require(added == proof.get("reactivated", []), "reactivated package list differs")
        else:
            folder = dest / "after"
        diagnostic = run["diagnostics"][0] if asking and not passing else w["diagnostic"]
        replays.append((rid, folder, diagnostic))
    require(
        runs[ids[1]]["project_features"] == a["project_features"]
        and runs[ids[2]]["project_features"] == b["project_features"],
        "baseline or withdrawal control drift",
    )
    if not execute:
        return
    name = report["family"]["plan"]["package"]
    with tempfile.TemporaryDirectory(prefix="bl-feature-") as tmp:
        for i, folder, diag in replays:
            run = runs[i]
            api, subject = paths(folder, name)
            check(folder, run, run["target"], name, diag, Path(tmp) / str(i), api, subject)
