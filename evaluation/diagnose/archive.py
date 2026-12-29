#!/usr/bin/env python3
"""Assemble pin-checked ordinary Cargo evidence and unpack it without executing it."""

import argparse
import hashlib
import io
import json
import lzma
import re
import tomllib
import zipfile
from pathlib import Path

from heldout import HERE, PIN, REPO, clients, gh, require, verify

STUDIES = json.loads((HERE / "archive-runs.json").read_text())
FROZEN = HERE / "archive.json.xz"
LIMIT = 48 * 1024 * 1024


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def check_path(path):
    require(
        re.fullmatch(
            r"(?:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/){2,9}(?:[a-z][a-z0-9_-]*\.json|[a-z]+\.lock|Cargo\.(?:toml|lock)|README\.md|lib\.rs|commit\.txt|exit\.txt)",
            path,
        ),
        "bad study member " + path[:150],
    )


def validate(files, studies):
    require(type(files) is dict and 50 < len(files) < 4000, "bad file inventory")
    for k, v in files.items():
        check_path(k)
        require(
            type(v) is str and len(v) < 3 * 1024 * 1024 and "\x00" not in v, "bad file type or size"
        )
        require(
            "-----BEGIN PRIVATE KEY" not in v and "ghp_" not in v and "github_pat_" not in v,
            "unexpected confidential data",
        )
        if k.endswith("lib.rs"):
            require(v == "", "downstream project must be empty")
        elif k.endswith(".json"):
            json.loads(v)
        elif k.endswith(".lock"):
            parsed = tomllib.loads(v)
            require(
                parsed.keys() == {"version", "package"} and parsed["version"] in (3, 4),
                "bad Cargo.lock",
            )
            for p in parsed["package"]:
                require(
                    "source" not in p
                    or p["source"] == "registry+https://github.com/rust-lang/crates.io-index",
                    "unexpected Cargo source",
                )
        elif k.endswith("Cargo.toml"):
            doc = tomllib.loads(v)
            require(
                set(doc) == {"package", "workspace", "dependencies"}
                and doc["package"].get("publish") is False,
                "only empty registry projects expected",
            )
            for dep in doc["dependencies"].values():
                if isinstance(dep, dict):
                    require(
                        set(dep) <= {"package", "version", "features", "default-features"},
                        "unsupported dependency input",
                    )
    roots = {k.split("/", 2)[0] + "/" + k.split("/", 2)[1] for k in files}
    expected = {
        group + "/" + item["name"] for group, spec in studies.items() for item in spec["artifacts"]
    }
    require(roots == expected, "study inventory drift")
    for r in roots:
        require(
            files[r + "/commit.txt"].strip() == studies[r.split("/")[0]]["commit"],
            "changed collector",
        )
    if "repairs" in studies:
        tables = [json.loads(v) for k, v in files.items() if k.endswith("/diagnosis.json")]
        require(len(tables) == 19, "incomplete paired repair comparison")
        proofs = [
            d["investigation"]["repair"]
            for d in tables
            if d.get("investigation") and d["investigation"]["repair"]
        ]
        require(
            len(proofs) == 11 and len({p["request"]["package"] for p in proofs}) >= 4,
            "missing feature evidence",
        )
        return
    population = clients()
    chosen = verify()
    for i, n in enumerate(population):
        record = PIN["records"][str(n)]
        key = f"screen/larger-graphs-{i % 6}/{n:04}/"
        require(json.loads(files[key + "record.json"]) == record, "changed graph classification")
        for side in ("before", "after"):
            if side in record:
                raw = files[key + side + ".lock"]
                require(sha(raw.encode()) == record[side]["lock"], "changed input lock")
                if n in chosen:
                    require(
                        raw == files[f"additional/heldout-{n}/inputs/{side}.lock"],
                        "different trial input",
                    )
    for group, spec in studies.items():
        for item in spec["artifacts"]:
            prefix = group + "/" + item["name"] + "/"
            if group == "historical":
                summary = json.loads(files[prefix + "summary.json"])
                require(
                    summary["cases"] == [["duo-auth-0.0.1", "reproduced", True]],
                    "historical verdict drift",
                )
            elif group == "additional":
                result = json.loads(files[prefix + "result.json"])
                require(
                    result["index"] in chosen
                    and result["state"]
                    == ("regression" if result["index"] == 2976 else "retained"),
                    "different additional finding",
                )
            elif group == "diagnoses":
                s = json.loads(files[prefix + "study.json"])
                require(
                    s["results"] and all(row[-1] == 0 for row in s["results"]),
                    "unexpected missing cases",
                )


def pack(dest, studies):
    files = {}
    for group, spec in sorted(studies.items()):
        run = json.loads(gh("runs/" + str(spec["run"])))
        require(
            run["head_repository"]["full_name"] == REPO
            and run["conclusion"] == "success"
            and run["path"] == spec["workflow"]
            and run["head_sha"] == spec["commit"],
            "invalid collector provenance",
        )
        for item in spec["artifacts"]:
            data = gh(f"artifacts/{item['id']}/zip")
            require(
                len(data) == item["size_in_bytes"] and "sha256:" + sha(data) == item["digest"],
                "unexpected Actions artifact",
            )
            key = group + "/" + item["name"] + "/"
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for f in z.infolist():
                    if f.is_dir():
                        continue
                    path = key + f.filename
                    check_path(path)
                    require(path not in files and f.file_size < 3 * 1024 * 1024, "invalid member")
                    files[path] = z.read(f).decode()
            print("Checked", key, item["digest"])
    validate(files, studies)
    raw = json.dumps(files, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    require(len(raw) < LIMIT, "archive too large")
    with dest.open("xb") as fp:
        fp.write(lzma.compress(raw, format=lzma.FORMAT_XZ, preset=6))
    require(unpack(dest, studies) == files, "reloaded data differ")


def unpack(source, studies=STUDIES):
    blob = source.read_bytes()
    decoder = lzma.LZMADecompressor(memlimit=64 * 1024 * 1024)
    raw = decoder.decompress(blob, max_length=LIMIT)
    require(decoder.eof and not decoder.unused_data and len(raw) < LIMIT, "oversized archive")
    records = json.loads(raw)
    validate(records, studies)
    print("Validated", len(records), "files, sha256", sha(blob))
    return records


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pack", action="store_true")
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--repairs", action="store_true", help="use the follow-up feature proof collection"
    )
    args = p.parse_args()
    studies = json.loads((HERE / "repair-runs.json").read_text()) if args.repairs else STUDIES
    source = HERE / "repairs.json.xz" if args.repairs else FROZEN
    if args.pack:
        pack(source, studies)
    records = unpack(source, studies)
    if args.out:
        args.out.mkdir(parents=True)
        for k, v in records.items():
            path = args.out / k
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as fp:
                fp.write(v.encode())


if __name__ == "__main__":
    main()
