#!/usr/bin/env python3
"""Reconstruct the nine workspace investigations and their patch controls without executing builds."""

import argparse
import hashlib
import io
import json
import lzma
import re
import subprocess
import tomllib
import zipfile
from pathlib import Path

from verify_locked import REGISTRY, coverage, package, records, require

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "patches.json.xz"
PINS = json.loads((HERE / "patch-inputs.json").read_text())
COMMIT = "4a44af0690f9bc1abc556cbb66762bfccf47db5f"
REPO = "nazeeh111/Branchline"
MEMBERS = re.compile(r"(?:cases|patched)/[0-9a-f]{4}/Cargo\.lock")
EXPECTED = {
    "sources-axum_rate_limiter": ("serde", ["derive"]),
    "sources-duo-auth": ("serde", ["derive"]),
    "sources-utapi-rs": ("serde", ["derive"]),
    "sources-pavex_session_memory_store": None,
    "workspace-bombay-grid": ("serde", ["derive"]),
    "workspace-cairo-lang-casm": ("cairo-lang-utils", ["parity-scale-codec", "schemars"]),
    "workspace-duo-auth": ("serde", ["derive"]),
    "workspace-ghapi": ("reqwest", ["form"]),
    "workspace-wayland-client": ("nix", ["fs", "poll"]),
}


def valid_file(name):
    return name in ("diagnosis.json", "workspace.patch") or bool(MEMBERS.fullmatch(name))


def api(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/" + path], timeout=180)


def acquire():
    data = {}
    for name, pin in PINS.items():
        info = json.loads(api(f"actions/runs/{pin['run']}"))
        require(
            info["head_sha"] == COMMIT
            and info["head_branch"] == "studies/workspace-repair"
            and info["head_repository"]["full_name"] == REPO
            and info["conclusion"] == "success",
            "study run did not complete from the frozen source",
        )
        item = json.loads(api(f"actions/artifacts/{pin['id']}"))
        require(
            item["name"] == name
            and item["workflow_run"]["id"] == pin["run"]
            and item["digest"] == "sha256:" + pin["sha256"],
            "unexpected Actions input",
        )
        blob = api(f"actions/artifacts/{pin['id']}/zip")
        require(
            len(blob) == pin["bytes"] and hashlib.sha256(blob).hexdigest() == pin["sha256"],
            "changed input",
        )
        with zipfile.ZipFile(io.BytesIO(blob)) as src:
            require(sum(i.file_size for i in src.infolist()) < 30_000_000, "oversized input")
            files = {}
            for path in src.namelist():
                if valid_file(path):
                    require(path not in files, "duplicate evidence file")
                    files[path] = src.read(path).decode()
            data[name] = files
    return data


def inventory(raw):
    entries = tomllib.loads(raw)["package"]
    selected = {
        (p["name"], p["version"], p["checksum"]) for p in entries if p.get("source") == REGISTRY
    }
    require(
        len(entries) == len(selected) + 1 and sum("source" not in p for p in entries) == 1,
        "wrong registry lock",
    )
    return selected


def requested(edits):
    return {(e["member"], package(e["package"]), f) for e in edits for f in e["features"]}


def validate(name, files):
    require(all(valid_file(p) for p in files), "unexpected file")
    doc = json.loads(files["diagnosis.json"])
    table = {row["mask"]: row for row in doc["trials"]}
    coverage(doc, table)
    full = (1 << len(doc["groups"])) - 1
    require(
        doc["exit"] == 1
        and doc["audit"]
        and doc["workspace"]["offline"]
        and doc["toolchain"]["rustc"].startswith("rustc 1.97.0 ")
        and len(table)
        == len(doc["trials"])
        == full + 1
        == (4 if name == "workspace-bombay-grid" else 2),
        "wrong comparison scope",
    )
    client = name.split("-", 1)[1].removesuffix("-grid")
    seen = {"diagnosis.json"}
    selected = {}
    for m, row in table.items():
        path = f"cases/{m:04x}"
        require(
            row["project"] == path
            and row["paired"]
            and row["status"] == ("fail" if m == full else "pass"),
            "unexpected original outcome",
        )
        if m == full:
            require(
                row["errors"]
                and all(
                    e["registry"] == name.startswith("workspace-") and e["package"] == client
                    for e in row["errors"]
                ),
                "wrong diagnostic owner",
            )
        want = records(doc["fixed"])
        for i, group in enumerate(doc["groups"]):
            want |= records(group["after"] if m & (1 << i) else group["before"])
        lock = path + "/Cargo.lock"
        require(inventory(files[lock]) == want, "wrong locked input")
        seen.add(lock)
        selected[m] = want
    p = doc["patch"]
    require(p["verified"] == (EXPECTED[name] is not None), "unexpected patch claim")
    if p["verified"]:
        seen.add("workspace.patch")
        require(
            p["scope"] == "updated"
            and p["path"] == "workspace.patch"
            and files["workspace.patch"] == p["diff"]
            and p["registry_packages"] == len(selected[full])
            and p["applied"]["status"] == "pass"
            and p["applied"]["artifacts"] == table[0]["artifacts"]
            and p["withdrawal"]
            == {k: table[full][k] for k in ("status", "artifacts", "errors", "reason")},
            "different application or withdrawal",
        )
        if name == "sources-duo-auth":
            require(
                p["diff"] == (HERE.parents[1] / "examples/duo-auth/workspace.patch").read_text(),
                "different author patch",
            )
        (edit,) = p["edits"]
        dep, features = EXPECTED[name]
        require(
            edit["introduced"] == name.startswith("workspace-")
            and edit["package"]["name"] == dep
            and sorted(edit["features"]) == features
            and package(edit["package"]) in selected[full]
            and edit["manifest"] == "Cargo.toml",
            "unexpected edit",
        )
        flags = requested(p["edits"])
        require(
            any(a["status"] == "pass" and requested(a["edits"]) == flags for a in p["attempts"]),
            "unobserved proposal",
        )
        missing = []
        for i in p["omissions"]:
            trial = p["attempts"][i]
            subset = requested(trial["edits"])
            require(
                trial["status"] == "fail"
                and trial["errors"]
                and subset < flags
                and len(subset) + 1 == len(flags),
                "invalid omission",
            )
            missing.extend(flags - subset)
        require(
            (not missing and len(flags) == 1)
            or (len(missing) == len(flags) and set(missing) == flags),
            "missing omission",
        )
        v = p["validation"]
        views = {r["mask"]: r for r in v["trials"]}
        coverage(v, views)
        require(
            views.keys() == table.keys()
            and len(views) == len(v["trials"])
            and not v["regressed"]
            and not v["blocked"]
            and v["fixed"] == [full],
            "incomplete rechecks",
        )
        incompatible = [0] if name in ("workspace-ghapi", "workspace-cairo-lang-casm") else []
        require(
            v["incompatible"] == incompatible
            and sorted(v["retained"]) == sorted(table.keys() - {full} - set(incompatible)),
            "unexpected repair scope",
        )
        for m, row in views.items():
            require(row["original"] == table[m]["status"], "changed original")
            if m in incompatible:
                require(
                    row["status"] == "unknown"
                    and row["reason"]
                    and package(edit["package"]) not in selected[m],
                    "overstated inference",
                )
            else:
                lock = f"patched/{m:04x}/Cargo.lock"
                require(
                    row["paired"]
                    and row["status"] == "pass"
                    and row["project"] + "/Cargo.lock" == lock
                    and inventory(files[lock]) == selected[m],
                    "release drift on edited manifest",
                )
                seen.add(lock)
    else:
        require(
            p.get("reason") and name == "sources-pavex_session_memory_store",
            "unexplained missing patch",
        )
    require(seen == files.keys(), "unbound files")
    return doc


def check(data):
    require(data.keys() == PINS.keys() == EXPECTED.keys(), "different cohort")
    for name, files in sorted(data.items()):
        doc = validate(name, files)
        v = doc["patch"].get("validation")
        print(
            name,
            len(doc["trials"]),
            "withheld"
            if not v
            else f"{len(v['fixed'])} fixed, {len(v['retained'])} retained, {len(v['incompatible'])} incompatible",
        )
    return data


def load():
    require(
        hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()
        == "46b6d53ebe2461792663e4f098b9fbfa7dd50f589f154b087d6892f851ddea62",
        "changed proof archive",
    )
    with lzma.open(ARCHIVE, "rb") as f:
        raw = f.read(30_000_001)
    require(len(raw) <= 30_000_000, "oversized study")
    return check(json.loads(raw))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", action="store_true")
    args = parser.parse_args()
    if args.pack:
        source = check(acquire())
        with lzma.open(ARCHIVE, "xt", encoding="utf-8") as out:
            json.dump(source, out, sort_keys=True, separators=(",", ":"))
    else:
        load()
