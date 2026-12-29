#!/usr/bin/env python3
"""Blind check of the CLI repair search against the frozen ordinary Cargo trials."""

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from build import container, prepare, verify
from registry import IMAGE, notice
from resolve import HERE, identity, require, write
from snapshot import unpack

# The program under test receives only the two unmodified source versions
# and the client. It does not receive the feature name, selector or verdict.
CHECK = """set -eu
mkdir /tmp/cargo
cp /input/cargo-config /tmp/cargo/config.toml
code=0
/input/branchline check /input/plan.json --out /tmp/observed --share-features --repair >&2 || code=$?
case "$code" in 0|1|3) ;; *) exit "$code" ;; esac
printf '%s\\n' "$code" >/tmp/observed/exit.txt
cd /tmp/observed
tar -cf - .
"""


def collect(blob, output):
    # The library ran only in the container. Copy regular text data and
    # refuse everything else, including links and paths outside the result.
    require(len(blob) < 24 * 1024 * 1024, "oversized report")
    output.mkdir()
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as data:
        for item in data:
            if item.isdir():
                continue
            require(item.isreg() and not item.issym() and not item.islnk(), "unexpected file type")
            path = Path(item.name)
            require(
                not path.is_absolute()
                and ".." not in path.parts
                and re.fullmatch("[A-Za-z0-9_./-]+", path.as_posix()),
                "bad report member",
            )
            dest = output / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as f:
                f.write(data.extractfile(item).read())


def plan(entry):
    return dict(
        schema=1,
        package=entry["before"]["package"],
        features=[],
        revisions=[dict(id=k, path="source/" + identity(entry[k])) for k in ("before", "after")],
        consumers=[
            dict(
                id="library",
                project=dict(
                    package=entry["client"]["package"], path="source/" + identity(entry["client"])
                ),
            )
        ],
    )


def compare(folder, n, record, version):
    code = int((folder / "exit.txt").read_text())
    report = json.loads((folder / "report.json").read_text())
    (row,) = report["comparisons"]
    old = record["state"]
    for r in report["runs"]:
        notice(
            "Unit",
            [
                n,
                r["role"],
                r["revision"],
                r["status"],
                (r.get("detail") or "")[:210],
                [
                    x
                    for x in (r.get("project_features") or {}).get("normal", [])
                    if x["package"] == "serde"
                ],
            ],
        )
    decision = [
        k
        for k in ("regressed", "retained", "unresolved", "repaired", "still_failing")
        if row[k]["count"]
    ]
    require(len(decision) == 1, "inconsistent assignment counts")
    status = decision[0]
    expected = {
        "reproduced": "regressed",
        "retained": "retained",
        "unknown": "unresolved",
        "baseline-failed": "unresolved",
    }[old]
    require(
        status == expected and code == {"retained": 0, "regressed": 1, "unresolved": 3}[status],
        f"{n} was {old}, expected {expected} but saw {status} with exit {code}",
    )
    repairs = [w.get("feature_repair") for w in row["witnesses"]]
    if old == "reproduced":
        (w,) = row["witnesses"]
        require(
            repairs[0] is not None
            and repairs[0]["request"] == dict(package="serde", feature="derive", version=version),
            "missing or incorrect feature repair",
        )
        d = w["diagnostic"]
        require(
            any(
                (r["code"], Path(r["file"]).name, r["line"], r["column"], r["message"])
                == (d["code"], d["file"], d["line"], d["column"], d["message"])
                for r in record["results"]["after"]["diagnostics"]
            ),
            "unmatched diagnostic",
        )
    else:
        require(not repairs, "unexpected repair or witness")
    return dict(
        index=n,
        client=record["client"],
        reference=old,
        decision=status,
        request=repairs[0]["request"] if repairs else None,
        checks=len(report["runs"]),
    )


def test(item, binary, dest, cache, control):
    n, entry, d, locks = item
    output = dest / f"{n:03d}"
    (output / "input").mkdir(parents=True)
    observed = output / "reports/observed"
    observed.parent.mkdir()
    with tempfile.TemporaryDirectory(prefix="branchline-test-") as tmp:
        base = Path(tmp).resolve()
        version = prepare(base, entry, d, locks, cache)
        write(base / "plan.json", plan(entry))
        shutil.copyfile(base / "plan.json", output / "input/plan.json")
        shutil.copy(binary, base / "branchline")
        # The resolver's implementation and comparison records stay outside
        # the container. The wrapper manifests may have disclosed the request.
        for phase in ("before", "after", "request", "withdraw"):
            shutil.rmtree(base / phase)
        (base / "cargo-config").write_text(
            (base / ".cargo/config.toml")
            .read_text()
            .replace('directory="vendor"', 'directory="/input/vendor"')
        )
        p = subprocess.run(
            [*container(base, ""), IMAGE, "sh", "-c", CHECK], timeout=1500, capture_output=True
        )
        require(
            p.returncode == 0, f"analysis failed on {n} with {p.returncode}: {p.stderr[-550:]!r}"
        )
        collect(p.stdout, observed)
        # New container, read-only receipts and no Branchline executable.
        # Each replay gets its own clean target directory in the tmpfs.
        (base / "branchline").unlink()
        replay = subprocess.run(
            [
                *container(base, ""),
                "--mount",
                f"type=bind,src={observed.resolve()},dst=/tmp/observed,readonly",
                "--mount",
                f"type=bind,src={HERE.parent},dst=/verifier,readonly",
                IMAGE,
                "sh",
                "-ec",
                "mkdir /tmp/cargo; cp /input/cargo-config /tmp/cargo/config.toml; "
                "exec python3 -B /verifier/verify.py /tmp/observed --replay-edits",
            ],
            timeout=1800,
            capture_output=True,
        )
        require(
            replay.returncode == 0, f"independent replay failed for {n}: {replay.stderr[-680:]!r}"
        )
        write(output / "replayed.json", json.loads(replay.stdout))
    record = json.loads((control / f"{n:03d}" / "record.json").read_text())
    trial = compare(observed, n, record, version)
    notice("Confirmed", trial)
    return trial


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--shard", type=int, choices=range(4), required=True)
    args = p.parse_args()
    os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
    args.output.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="bl-records-") as temp:
        root = Path(temp)
        unpack(root / "locks", only=f"resolved-{args.shard}")
        unpack(root / "control", only=f"shared-feature-{args.shard}")
        trials = [
            test(item, args.binary, args.output, root / "cache", root / "control")
            for item in verify(root / "locks", args.shard)
        ]
        write(args.output / "summary.json", dict(image=IMAGE, results=trials))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        notice("Incomplete", str(exc)[:840])
        raise
