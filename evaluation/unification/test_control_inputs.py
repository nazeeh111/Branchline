#!/usr/bin/env python3
"""Reject interventions that change a client's request, source or actual compiler input."""

import tempfile
from copy import deepcopy
from pathlib import Path

from catalog import read
from control_inputs import expected, inputs, validate_edges
from other_causes import CASES
from resolve import HERE
from snapshot import ARCHIVES, unpack


def reject(call, reason):
    try:
        call()
    except ValueError as exc:
        if str(exc) == reason:
            return
        raise
    raise ValueError("accepted invalid control: " + reason)


def test(root, name, edges):
    source, studies = ARCHIVES["controls"]
    unpack(root, only="explanation-" + name, source=source, studies=studies)
    data = inputs(root, name)
    case = expected(name)
    validate_edges(data, case, edges)
    for label in ("request-0", "withdraw"):
        manifest = root / label / "Cargo.toml"
        original = manifest.read_text()
        old = name + '="=' + case["version"] + '"'
        changed = name + '={version="=' + case["version"] + '",features=["unexpected"]}'
        if old not in original:
            raise ValueError("test lacks the original client dependency")
        manifest.write_text(original.replace(old, changed))
        reject(lambda: inputs(root, name), "changed intervention manifest or source")
        manifest.write_text(original)
        source_file = root / label / "src/lib.rs"
        source_file.write_text("fn extra() {}")
        reject(lambda: inputs(root, name), "changed intervention manifest or source")
        source_file.write_bytes(b"")
    lock = root / "request-0/Cargo.lock"
    original = lock.read_text()
    api = case["releases"][1].rsplit("-", 1)[0]
    symbol = f'name = "{name}"'
    prefix, body = original.split(symbol, 1)
    lock.write_text(prefix + symbol + body.replace(f' "{api}",', ' "substituted",', 1))
    reject(lambda: inputs(root, name), "wrong client or selected API edge")
    lock.write_text(original)
    for key, value in (
        ("features", ["different"]),
        ("api", "unrelated-0.1.2"),
        ("extern", "libother-0000.rmeta"),
        ("lock", "f" * 64),
    ):
        damaged = deepcopy(edges)
        damaged["after"][key] = value
        reject(
            lambda: validate_edges(data, case, damaged),
            "client compiler input or API artifact drift",
        )
    if name == "ghapi":
        damaged = deepcopy(edges)
        damaged["request-0"]["reexport"] = "libreqwest-9999.rmeta"
        reject(lambda: validate_edges(data, case, damaged), "different reqwest edge")
    validate_edges(inputs(root, name), case, edges)


if __name__ == "__main__":
    all_edges = read(HERE / "compiler-edges.json")["cases"]
    with tempfile.TemporaryDirectory(prefix="edge-tests-") as tmp:
        for item in CASES:
            test(Path(tmp) / item, item, all_edges[item])
    print("Rejected 37 changes to the four intervention experiments and rechecked intact inputs")
