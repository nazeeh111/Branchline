#!/usr/bin/env python3
"""Resolve no new inputs. Diagnose all archived larger clients that lost the feature."""

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from collections import Counter
from pathlib import Path

from cohort import HOST, SHARDS, clients, identity, require, wrapper, write
from study import CHECK, cargo, collect, command, digest, inventory, notice, read

HERE = Path(__file__).resolve().parent
PIN = read(HERE / "cohort.json")
REPO = "nazeeh111/Branchline"


def verify():
    rows = clients()
    data = PIN["records"]
    require(set(data) == set(map(str, rows)), "different graph study population")
    counts = Counter()
    for n, row in rows.items():
        r = data[str(n)]
        require(
            (r["client"], r["old"], r["new"])
            == tuple(identity(row[k]) for k in ["client", "before", "after"]),
            "wrong record identity",
        )
        state = r["state"]
        if "after" in r:
            old = r["before"]
            new = r["after"]
            if old["shared"] != new["shared"] or old["client"] != new["client"]:
                expected = "drift"
            elif "derive" not in old["active"]:
                expected = "absent"
            elif "derive" in new["active"]:
                expected = "still-enabled"
            else:
                expected = "lost"
            require(expected == state, "status differs from graph")
        else:
            require(state in ("no-library", "unresolved") and r["reason"], "missing graph")
        counts[state] += 1
    require(
        counts == {"lost": 6, "still-enabled": 40, "no-library": 5, "unresolved": 6},
        "different screen",
    )
    return [n for n in rows if data[str(n)]["state"] == "lost"]


def gh(endpoint):
    return subprocess.check_output(
        ["gh", "api", "repos/" + REPO + "/actions/" + endpoint], timeout=120
    )


def download(n, root):
    run = json.loads(gh("runs/" + str(PIN["run"])))
    require(
        run["head_sha"] == PIN["commit"]
        and run["path"] == PIN["workflow"]
        and run["conclusion"] == "success"
        and run["head_repository"]["full_name"] == REPO,
        "different graph study provenance",
    )
    row = clients()[n]
    shard = list(clients()).index(n) % SHARDS
    item = PIN["artifacts"][shard]
    require(item["name"] == f"larger-graphs-{shard}", "wrong shard")
    data = gh(f"artifacts/{item['id']}/zip")
    require(
        len(data) == item["size_in_bytes"]
        and "sha256:" + hashlib.sha256(data).hexdigest() == item["digest"],
        "different frozen archive",
    )
    rec = PIN["records"][str(n)]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        require(
            z.read("commit.txt").decode().strip() == PIN["commit"]
            and json.loads(z.read(f"{n:04}/record.json")) == rec,
            "different archived observation",
        )
        root.mkdir(parents=True)
        for side in ["before", "after"]:
            key = f"{n:04}/{side}.lock"
            require(z.getinfo(key).file_size < 3 * 1024 * 1024, "oversized lock")
            raw = z.read(key)
            require(
                hashlib.sha256(raw).hexdigest() == rec[side]["lock"], "different archived input"
            )
            locked = inventory(raw.decode())
            for spec in (row["client"], row[side]):
                require(
                    locked[spec["package"], spec["version"]] == spec["sha256"], "unexpected package"
                )
            (root / (side + ".lock")).write_bytes(raw)


def run(n, root, binary, out):
    row = clients()[n]
    runtime = Path(
        subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
    ).resolve()
    require(
        json.loads(subprocess.check_output([binary, "reproduce", "--json"])) == [],
        "expected catalogue-free binary",
    )
    with tempfile.TemporaryDirectory(prefix="heldout-") as t:
        base = Path(t).resolve()
        vendor = base / "vendor"
        vendor.mkdir()
        for side, filename in [("before", "old.lock"), ("after", "new.lock")]:
            p = base / side
            (p / "src").mkdir(parents=True)
            (p / "src/lib.rs").touch()
            (p / "Cargo.toml").write_text(wrapper(row, False))
            lock = root / (side + ".lock")
            require(digest(lock) == PIN["records"][str(n)][side]["lock"], "wrong original lock")
            shutil.copyfile(lock, p / "Cargo.lock")
            cargo(
                p, "vendor", "--quiet", "--locked", "--versioned-dirs", "--no-delete", str(vendor)
            )
            shutil.copyfile(lock, base / filename)
            shutil.rmtree(p)
        shutil.copy(binary, base / "branchline")
        (base / "cargo-config").write_text(
            '[source.crates-io]\nreplace-with="frozen"\n[source.frozen]\ndirectory="/input/vendor"\n'
        )
        p = subprocess.run(
            [*command(base, runtime), "sh", "-ec", CHECK, "study", "--target", HOST],
            capture_output=True,
            timeout=2400,
        )
        notice("Search", [n, p.stderr.decode(errors="replace")[-1300:]])
        require(p.returncode == 0, "diagnostic executable failed")
        collect(p.stdout, out)
    doc = read(out / "diagnosis.json")
    client = doc["client"]
    require(
        client["name"] == row["client"]["package"]
        and client["version"] == row["client"]["version"]
        and client["checksum"] == row["client"]["sha256"]
        and doc["exit"] == int((out / "exit.txt").read_text()),
        "wrong tested client",
    )
    table = {r["mask"]: r for r in doc["trials"]}
    end = (1 << len(doc.get("groups", []))) - 1
    for k, side in [(0, "before"), (end, "after")]:
        if k not in table or table[k]["status"] == "unknown":
            continue
        case = out / "cases" / f"{k:04x}"
        require(
            table[k]["paired"]
            and table[k]["client_features"] == PIN["records"][str(n)][side]["client"]
            and inventory((case / "Cargo.lock").read_text())
            == inventory((root / (side + ".lock")).read_text())
            and (case / "src/lib.rs").read_bytes() == b"",
            "different endpoint trial",
        )
        request = tomllib.loads((case / "Cargo.toml").read_text())["dependencies"]
        require(
            request
            == {
                "client": {
                    "package": client["name"],
                    "version": "=" + client["version"],
                    "default-features": True,
                    "features": [],
                }
            },
            "unexpected request",
        )
    a, b = [table.get(k, {}).get("status", "unknown") for k in (0, end)]
    result = (
        "unknown"
        if "unknown" in (a, b)
        else "baseline-failed"
        if a == "fail"
        else "retained"
        if b == "pass"
        else "regression"
    )
    one = (table.get(end, {}).get("errors") or [None])[0]
    proof = (doc.get("investigation") or {}).get("repair")
    if result == "regression":
        require(
            [(r["active"], r["requesters"]) for r in doc["providers"]]
            == [(True, ["serde_with v3.6.0"]), (False, [])],
            "unexpected larger client contribution",
        )

        require(
            proof
            and proof["request"]["package"] == "serde"
            and proof["request"]["features"] == ["derive"]
            and proof["baseline"],
            "did not recover the direct request",
        )
        notice(
            "Restored",
            [
                n,
                proof["request"],
                proof["updated"]["status"],
                proof["baseline"]["status"],
                proof["withdrawal"]["status"],
            ],
        )
    else:
        require(not proof, "reported a repair without a regression")
    notice("Classification", [n, identity(row["client"]), result, a, b, doc["exit"], one])
    return result


if __name__ == "__main__":
    selected = verify()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=int, choices=selected)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--binary", type=Path)
    args = parser.parse_args()
    inputs = args.folder / "inputs"
    if not args.binary:
        download(args.index, inputs)
    else:
        os.environ.update(CARGO_TERM_COLOR="never", RUSTC_WRAPPER="", RUSTC_WORKSPACE_WRAPPER="")
        state = run(args.index, inputs, args.binary.resolve(), args.folder / "observed")
        write(args.folder / "result.json", dict(index=args.index, state=state))
