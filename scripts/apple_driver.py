"""Cross-package the current two CLI commands with the byte-identical pinned nightly driver."""

import hashlib
import json
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = json.loads((ROOT / "releases/v0.7.0/apple-driver.json").read_text())
TARGET = "aarch64-apple-darwin"


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def contents(archive, binaries):
    if digest(archive.read_bytes()) != PIN["sha256"] or PIN["target"] != TARGET:
        raise ValueError("unexpected native driver input")
    for src, sha in PIN["sources"].items():
        if digest((ROOT / src).read_bytes()) != sha:
            raise ValueError("driver source changed. Build and test on a native runner")
    payload = {}
    with tarfile.open(archive, "r:gz") as bundle:
        for f, sha in PIN["driver"].items():
            blob = bundle.extractfile(PIN["archive"].removesuffix(".tar.gz") + "/" + f).read()
            if digest(blob) != sha:
                raise ValueError(f"different native driver executable {f}")
            payload[f] = blob
    for exe in ("branchline", "cargo-branchline"):
        p = binaries / exe
        if not p.is_file() or p.is_symlink():
            raise ValueError(f"expected binary: {p}")
        payload["bin/" + exe] = p.read_bytes()
    if any(not data.startswith(bytes.fromhex("cffaedfe0c000001")) for data in payload.values()):
        raise ValueError("expected Apple Silicon executables")
    payload["DRIVER-SOURCE.json"] = (json.dumps(PIN, sort_keys=True, indent=2) + "\n").encode()
    return payload
