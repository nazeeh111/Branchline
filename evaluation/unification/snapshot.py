#!/usr/bin/env python3
"""Pack pinned public run outputs as data. Never execute files from a result archive."""

import argparse
import hashlib
import io
import json
import lzma
import re
import subprocess
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STUDIES = json.loads((HERE / "studies.json").read_text())
FROZEN = HERE / "cargo-results.json.xz"
REPOSITORY = "nazeeh111/Branchline"
MAX = 64 * 1024 * 1024
HISTORY = {
    **json.loads((HERE / "time-runs.json").read_text()),
    "graphs": json.loads((HERE / "survey-run.json").read_text()),
    "builds": json.loads((HERE / "comparisons.json").read_text()),
}
ARCHIVES = {
    "migrations": (
        HERE / "migrations-results.json.xz",
        json.loads((HERE / "migrations-run.json").read_text()),
    ),
    "controls": (
        HERE / "controls-results.json.xz",
        json.loads((HERE / "controls.json").read_text()),
    ),
    "checks": (HERE / "checks-results.json.xz", json.loads((HERE / "rechecks.json").read_text())),
    "cargo": (FROZEN, STUDIES),
    "history": (HERE / "history-results.json.xz", HISTORY),
}


def require(ok, text):
    if not ok:
        raise ValueError(text)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def check_name(key):
    require(
        re.fullmatch(
            r"(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/){1,10}"
            r"(?:Cargo\.(?:toml|lock)|[a-z0-9_][a-z0-9_.-]*\.json|[a-z]+\.lock|(?:exit|commit)\.txt|lib\.rs|(?:README|summary)\.md|branchline\.sarif)",
            key,
        ),
        f"unexpected member {key!r}",
    )


def decode(blob, studies=STUDIES):
    decoder = lzma.LZMADecompressor(memlimit=64 * 1024 * 1024)
    plain = decoder.decompress(blob, max_length=MAX)
    require(decoder.eof and not decoder.unused_data, "invalid or excessive archive")
    files = json.loads(plain)
    require(isinstance(files, dict), "expected a flat data map")
    expected = set()
    for group in studies.values():
        for item in group["archives"]:
            name = item["name"]
            if name == "registry-leads":
                continue  # reconstructed from the registry and its own pinned digest
            expected.add(name)
            require(files[name + "/commit.txt"].strip() == group["commit"], "commit mismatch")
    require({p.split("/")[0] for p in files} == expected, "incomplete cohort")
    for k, v in files.items():
        check_name(k)
        require(
            type(v) is str
            and not any(x in v for x in ("\0", "/home/runner/", "/Users/", "/private/var/")),
            f"non-portable evidence in {k}",
        )
        if k.endswith(".rs"):
            if k.startswith("migration-"):
                from migrations import PROBES, SPECS

                name, phase, rest = k.split("/", 2)
                bodies = {p: SPECS[name.removeprefix("migration-")][b] for p, _, b in PROBES}
                require(rest == "src/lib.rs" and v == bodies.get(phase, ""), "unexpected API probe")
            else:
                require(v == "", "expected empty library")
    return files


def gh(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPOSITORY}/actions/{path}"], timeout=120)


def pack(output, *, source=None, studies=STUDIES):
    files = {}
    total = 0
    for group in studies.values():
        if not source:
            run = json.loads(gh(f"runs/{group['run']}"))
            require(
                run["head_repository"]["full_name"] == REPOSITORY
                and run["path"] == group["workflow"]
                and run["head_sha"] == group["commit"]
                and run["conclusion"] == "success",
                "unexpected workflow identity",
            )
        for spec in group["archives"]:
            label = spec["name"]
            if label == "registry-leads":
                continue
            data = (
                (source / (label + ".zip")).read_bytes()
                if source
                else gh(f"artifacts/{spec['artifact']}/zip")
            )
            require(
                len(data) == spec["bytes"] and sha(data) == spec["sha256"],
                f"{label} artifact drift",
            )
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for item in archive.infolist():
                    if item.is_dir() or item.filename.endswith("/report.html"):
                        continue
                    key = label + "/" + item.filename
                    check_name(key)
                    total += item.file_size
                    require(key not in files and total < MAX, "ambiguous or too large")
                    text = archive.read(item).decode()
                    # Cargo includes the runner's cache in some resolution errors.
                    # Normalize that location in JSON diagnostics only. The input
                    # archive digests are checked above, before this substitution.
                    if label.startswith("explanation-") and key.endswith(".json"):
                        # Store only source locations and hashes, with URLs to the
                        # original upstream lines. Omit source text from the archive.
                        record = json.loads(text)
                        if "sites" in record:
                            record["sites"] = [entry[:2] for entry in record["sites"]]
                            text = json.dumps(record, indent=2, sort_keys=True) + "\n"
                    if key.endswith(".json") and "/home/runner/" in text:
                        print("Normalized hosted cache prefix in", key, flush=True)
                        text = text.replace("/home/runner/", "<runner-home>/")
                        json.loads(text)
                    files[key] = text
            print(label, spec["sha256"], flush=True)
    payload = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    blob = lzma.compress(payload, preset=6)
    require(decode(blob, studies) == files, "data drift")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as f:
        f.write(blob)
    print(f"Verified {len(files)} members, {len(blob)} compressed bytes, SHA-256 {sha(blob)}")


def unpack(output, only=None, source=FROZEN, studies=STUDIES):
    blob = source.read_bytes()
    files = decode(blob, studies)
    output.mkdir(parents=True)
    count = 0
    for k, v in files.items():
        group, rel = k.split("/", 1)
        if only is not None and only != group:
            continue
        p = output / (rel if only else k)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("xb") as dest:
            dest.write(v.encode())
        count += 1
    require(count > 0, "empty selection")
    print("Verified and unpacked", count, "members from", sha(blob))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    cmd = p.add_subparsers(required=True, dest="cmd")
    get = cmd.add_parser("pack", help="Rebuild from the original action ZIPs")
    get.add_argument("output", type=Path)
    get.add_argument("--from-zips", type=Path)
    restore = cmd.add_parser("unpack", help="Materialize the pinned Cargo data in a new directory")
    restore.add_argument("output", type=Path)
    restore.add_argument("--only")
    for action in (get, restore):
        action.add_argument("--dataset", choices=ARCHIVES, default="cargo")
    args = p.parse_args()
    path, studies = ARCHIVES[args.dataset]
    if args.cmd == "pack":
        pack(args.output, source=args.from_zips, studies=studies)
    else:
        unpack(args.output, only=args.only, source=path, studies=studies)
