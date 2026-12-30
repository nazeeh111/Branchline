#!/usr/bin/env python3
"""Build and independently check a portable set of interaction and rollback reports."""

import argparse
import hashlib
import html
import json
import lzma
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "evaluation/diagnose"
sys.path.insert(0, str(HERE))
import verified_patches  # noqa: E402
from verify_locked import require, validate  # noqa: E402

VERSION = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
NAME = f"branchline-{VERSION}-diagnoses"


def material():
    path = HERE / "repairs.json.xz"
    pin = "dffa59bedcdd80ad1745c43106d082df58e4395361b33036965b3280971e2198"
    require(hashlib.sha256(path.read_bytes()).hexdigest() == pin, "different diagnosis data")
    items = json.loads(lzma.decompress(path.read_bytes(), memlimit=64 * 1024 * 1024))
    proof = HERE / "requesters.json"
    require(
        hashlib.sha256(proof.read_bytes()).hexdigest()
        == "fb429124786597e684ad6cbab8c8992ec2b7b2e478829a0a336d0dc3fb214e30",
        "changed requesters",
    )
    requests = json.loads(proof.read_text())["records"]
    result = {}
    for path, raw in items.items():
        if not path.endswith("/diagnosis.json"):
            continue
        doc = json.loads(raw)
        base = path.rsplit("/", 1)[0] + "/"
        key = base.split("/")[-2]
        if key == "observed":
            key = doc["client"]["name"]
        require(key not in result and key.replace("-", "_").isidentifier(), "bad case name")
        files = {
            k[len(base) :]: v
            for k, v in items.items()
            if k.startswith(base) and not k.endswith("exit.txt")
        }
        if key in requests and key != "duo-auth":
            # The additional duo-auth experiment and publication-day trial
            # used different resolutions. Do not join their provider tables.
            rows = requests[key]["requests"]
            expected = doc["investigation"]["repair"]["request"]
            require(
                sorted((m, f) for m, f, _, _ in rows)
                == sorted((t["mask"], f) for t in doc["trials"] for f in expected["features"]),
                "wrong provider selection",
            )
            doc["providers"] = [
                dict(
                    mask=m,
                    feature=f,
                    active=active,
                    requesters=sources,
                    reason="No matching unit" if active is None else None,
                )
                for m, f, active, sources in rows
            ]
            doc["provider_source"] = {"run": 52639592144, "job": requests[key]["job"]}
            files["diagnosis.json"] = json.dumps(doc, indent=2, ensure_ascii=True) + "\n"
        result[key] = (doc, files)
    require(len(result) == 19, "unexpected report count")
    include_workspaces(result)
    return result


def include_workspaces(result):
    # Recorded paths in the raw JSON belong to the experimental machine.
    # Never offer a live command in a downloaded workspace snapshot.
    for key, files in verified_patches.load().items():
        doc = json.loads(files["diagnosis.json"])
        doc["workspace"]["archived"] = True
        doc["workspace"]["output"] = None
        doc["client"]["name"] = key.split("-", 1)[1].removesuffix("-grid")
        for group in (doc, doc["patch"].get("validation", {})):
            for row in group.get("trials", []):
                row.pop("command", None)
        files["diagnosis.json"] = json.dumps(doc, indent=2, sort_keys=True) + "\n"
        result[key] = (doc, files)


def patch_entry(key, doc):
    name = html.escape(doc["client"]["name"])
    mode = "Original client" if key.startswith("sources-") else "Downstream project"
    state = "No verified patch"
    result = "Migration control"
    if doc["patch"]["verified"]:
        view = doc["patch"]["validation"]
        state = "Verified patch"
        result = f"{len(view['fixed'])} fixed · {len(view['retained'])} still passing · {view['coverage']['unresolved']['count']} unresolved"
    return f'<a href="{key}/index.html"><div><b>{name}</b><p>{mode}</p></div><div><strong>{state}</strong><p>{result}</p></div><span aria-hidden="true">→</span></a>'


def gallery(records):
    def entry(key):
        doc = records[key][0]
        repair = (doc.get("investigation") or {}).get("repair")
        req = repair and repair["request"]
        version = doc["client"]["version"]
        title = {
            "bombay-grid": "Bombay · two updates",
            "bombay-2024": "Bombay · 2024 control",
            "bombay": "Bombay · 2026",
        }.get(key, key)
        if repair:
            state = "Feature request"
            fix = req["package"] + " / " + ", ".join(req["features"])
        elif doc["exit"] == 1:
            state = "Rollback"
            fix = "No feature intervention verified"
        else:
            state = "Retained"
            fix = "Both releases compiled"
        labels = " + ".join(doc["coverage"]["names"])
        words = [html.escape(text) for text in (title, version, state, fix, labels)]
        title, version, state, fix, labels = words
        return f'<a href="{key}/index.html"><div><b>{title}</b> <small>{version}</small><p>{labels}</p></div><div><strong>{state}</strong><p>{fix}</p></div><span aria-hidden="true">→</span></a>'

    first = ["bombay-grid", "duo-auth", "wayland-client", "cairo-lang-casm", "ghapi"]
    workspaces = [k for k, (doc, _) in records.items() if "workspace" in doc]
    leading = ["sources-duo-auth", "workspace-bombay-grid", "workspace-wayland-client"]
    extra = "".join(
        patch_entry(k, records[k][0]) for k in leading + sorted(set(workspaces) - set(leading))
    )
    cards = "".join(entry(k) for k in first + sorted(set(records) - set(first) - set(workspaces)))
    return (
        """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Branchline · Investigate an update</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f6f7f9;color:#151c29;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header{background:white;border-bottom:1px solid #e0e4ea;padding:16px 0;font-size:21px;font-weight:680;letter-spacing:-.04em}
main,header div{margin:auto;width:min(920px,100% - 44px)}h1{font-size:clamp(30px,5vw,44px);letter-spacing:-.045em;line-height:1.12;margin:42px 0 16px}p{margin:0;color:#586478}
section{margin:26px 0;border:1px solid #dde2e8;background:white;overflow:hidden;border-radius:14px}a{padding:18px 24px;text-decoration:none;color:inherit;border-bottom:1px solid #e2e6eb;display:grid;grid-template-columns:1fr 1fr auto;align-items:center;gap:18px;overflow-wrap:anywhere}a:last-child{border-bottom:0}a:hover,a:focus-visible{background:#faf2f6;outline:2px solid #94305d;outline-offset:-2px}small,a p{font-size:14px;color:#53627a}a p{margin-top:3px}strong{font-size:14px;color:#156344}span{color:#9c2a5c;font-size:21px}footer{font-size:14px;color:#566174;margin-bottom:40px}@media(max-width:625px){a{grid-template-columns:minmax(0,1fr) auto;gap:9px;padding:16px}a span{grid-column:2;grid-row:1/3}a div{grid-column:1}main,header div{width:calc(100% - 32px)}}
</style></head><body><header><div>Branchline</div></header><main>
<h1>Which update broke the build?</h1>
<p>Explore 19 lockfile comparisons and nine workspace investigations. Start with duo-auth to see the one-line fix on the original project. In Bombay, either change works on its own and both together break the build.</p>
<h2>Workspace patches</h2><p>Compare the working tree and the edited manifests. These snapshots include the verified diffs and lockfiles. They require the original source projects to build.</p>
<section>"""
        + extra
        + """</section><h2>Isolated projects</h2><p>Choose versions, inspect diagnostics and replay an example in ordinary Cargo.</p><section>"""
        + cards
        + """</section>
<footer>19 isolated comparisons · 64 Cargo projects · 9 workspace investigations · 8 patches. Recorded on Linux x86-64. No network is required to explore them. Run commands inside each comparison directory. Compiling third-party dependencies can execute code. Review or isolate the build first.</footer></main></body></html>"""
    )


def verify(root, commit):
    require((root / "commit.txt").read_text() == commit + "\n", "different source")
    records = material()
    require((root / "index.html").read_text() == gallery(records), "different index page")
    names = {"commit.txt", "index.html"}
    total = 0
    for key, (doc, files) in records.items():
        for rel, expected in files.items():
            file = root / key / rel
            require(
                file.is_file() and file.read_bytes() == expected.encode(),
                "changed report member " + key + "/" + rel,
            )
            names.add(key + "/" + rel)
        if "workspace" not in doc:
            total += len(validate(root / key, doc))
        page = (root / key / "index.html").read_text()
        names.add(key + "/index.html")
        require(
            page.count("</script>") == 2
            and ".innerHTML" not in page
            and "default-src 'none'" in page,
            "unsafe page",
        )
        require(
            json.loads(page.split('id="data">', 1)[1].split("</script>", 1)[0]) == doc,
            "different embedded compiler results",
        )
    require(
        total == 64
        and {f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()} == names,
        "unexpected files or unverified project",
    )
    print("Verified 19 reports with 64 Cargo projects, 9 workspace investigations and 8 diffs")


def build(binary, output):
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=ROOT).strip()
    with tempfile.TemporaryDirectory(prefix="branchline-reports-") as tmp:
        root = Path(tmp) / NAME
        root.mkdir()
        records = material()
        (root / "commit.txt").write_text(commit + "\n")
        (root / "index.html").write_text(gallery(records))
        for key, (_, files) in records.items():
            for rel, text in files.items():
                file = root / key / rel
                require(file.resolve().is_relative_to(root.resolve()), "invalid pinned name")
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(text.encode())
            subprocess.run(
                [binary, "render", root / key, "--out", root / key / "index.html"],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=45,
            )
        verify(root, commit)
        output.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output / (NAME + ".zip"), "x", compression=zipfile.ZIP_DEFLATED) as z:
            for path in sorted(f for f in root.rglob("*") if f.is_file()):
                item = zipfile.ZipInfo(
                    path.relative_to(root.parent).as_posix(), (2020, 1, 1, 0, 0, 0)
                )
                item.external_attr = 0o100644 << 16
                z.writestr(
                    item, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/branchline")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    build(args.binary.resolve(), args.out)
