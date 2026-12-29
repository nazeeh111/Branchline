#!/usr/bin/env python3
"""Render checked records and compare the offline viewer to the complete saved data."""

import argparse
import json
import subprocess
import tempfile
from copy import deepcopy
from pathlib import Path

from archive import HERE, unpack
from verify_locked import require, validate


def render(binary, folder, out, name, data):
    source = folder / "diagnosis.json"
    if data:
        source.write_text(json.dumps(data))
    dest = out / f"{name}.html"
    subprocess.run([binary, "render", folder, "--out", dest], check=True)
    page = dest.read_text()
    require(
        "default-src 'none'" in page and ".innerHTML" not in page and page.count("</script>") == 2,
        "insecure document",
    )
    embedded = json.loads(page.split('id="data">', 1)[1].split("</script>", 1)[0])
    require(embedded == json.loads(source.read_text()), "viewer changed the study data")
    return embedded


def reject(root, doc, change, text):
    sample = deepcopy(doc)
    change(sample)
    try:
        validate(root, sample)
    except ValueError as e:
        require(text in str(e), "different refusal: " + str(e))
        return
    raise ValueError("accepted mutation " + text)


def check(binary, out):
    out.mkdir(parents=True)
    files = unpack(HERE / "repairs.json.xz", json.loads((HERE / "repair-runs.json").read_text()))
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        for k, v in files.items():
            p = base / k
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(v)
        variants = []
        for p in sorted(base.rglob("diagnosis.json")):
            label = p.parent.name
            if label == "observed":
                label = p.parent.parent.name
            doc = render(binary, p.parent, out, label, None)
            validate(p.parent, doc)
            variants.append(label)
            if label == "bombay-grid":
                mutations = [
                    (
                        lambda d: d["coverage"]["minimal_failures"].clear(),
                        "unjustified minimal failures",
                    ),
                    (
                        lambda d: d["coverage"]["minimal_rollbacks"].pop(),
                        "unjustified minimal rollbacks",
                    ),
                    (lambda d: d["coverage"]["failed"].update(count=2), "different coverage count"),
                    (lambda d: d["coverage"]["nodes"][0].update(on=125), "bad decision node"),
                    (lambda d: d["trials"][1].update(project="../other"), "project identity drift"),
                    (lambda d: d["trials"][1].update(paired=False), "clean check missing"),
                    (lambda d: d["fixed"][0].update(checksum="a" * 64), "wrong project inventory"),
                    (
                        lambda d: d["investigation"]["repair"]["updated"].update(
                            client_features=["other"]
                        ),
                        "wrong feature check",
                    ),
                    (
                        lambda d: d["investigation"]["repair"]["withdrawal"].update(errors=[]),
                        "withdrawal",
                    ),
                    (lambda d: d["investigation"]["repair"].update(hints=[]), "unsupported repair"),
                    (lambda d: d.update(exit=0), "incorrect gate"),
                ]
                for fun, text in mutations:
                    reject(p.parent, doc, fun, text)
                hostile = deepcopy(doc)
                hostile["trials"][1]["errors"][0]["message"] = (
                    "</script><img src=x onerror=alert(1)>"
                )
                hostile["trials"][1]["project"] = "../../unsafe;echo"
                render(binary, p.parent, out, "hostile", hostile)
                p.write_text(files[str(p.relative_to(base))])
            if label == "wayland-client":
                reject(
                    p.parent,
                    doc,
                    lambda d: d["investigation"]["repair"]["omissions"].pop(),
                    "omission",
                )
        require(len(set(variants)) == 19, "missing report pages")
        (out / "names.json").write_text(json.dumps(variants))
    print("Rendered 19 reports and rejected 12 corrupted proofs.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    check(args.binary.resolve(), args.output)
