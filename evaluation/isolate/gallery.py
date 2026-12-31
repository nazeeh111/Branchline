#!/usr/bin/env python3
"""Freeze inspected studies and build a network-free, byte-checked teaching archive."""

import argparse
import hashlib
import html
import json
import lzma
import re
import stat
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

import bounded
import history
from sources import snapshot
from sources import verify as verify_sources
from verify import ROOT, replay, require, validate

HERE = Path(__file__).resolve().parent
DATA = HERE / "results/source-studies.json.xz"
VERSION = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
NAME = f"branchline-{VERSION}-edits"
ORIGIN = "5c6f16a08b7fde58dfd2b0c3d15761e3353db2fb"
GROUPS = {"bounded": bounded.CASES, "history": history.CASES}
EXPECTED = {
    "once_cell": (16, 8, 4, 4),
    "itoa": (4, 2, 2, 0),
    "bytes": (128, 6, 4, 118),
    "arrayvec": (64, 32, 16, 16),
}
PROHIBITED = (
    b"/Users/",
    b"/var/folders/",
    b"/private/",
    b"/home/",
    b"github_pat_",
    b"ghp_",
    b"BEGIN PRIVATE KEY",
)


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def safe(name, data):
    path = PurePosixPath(name)
    require(
        name == str(path)
        and not path.is_absolute()
        and path.parts
        and ".." not in path.parts
        and not any(c in name for c in "\\\0\n\r:")
        and not any(p in data for p in PROHIBITED),
        f"unpublishable file {name!r}",
    )


def cases():
    for group, entries in GROUPS.items():
        for name, row in entries.items():
            yield group, name, row[:2]


def ensure(text):
    require(re.fullmatch("[0-9a-f]{40}", text), "wrong source commit")
    return text


def checked_files(data):
    (pair,) = data["projects"]
    require(pair["confirmed"] and pair["directory"] == "cases/p1-1", "no exported comparison")
    wanted = {"report.json", "summary.md"}
    for a in pair["attempts"]:
        prefix = pair["directory"] + "/" + a["side"]
        require(any(p.startswith("LICENSE") for p in a["files"]), "missing dependency license")
        wanted.update(prefix + "/api/" + p for p in a["files"])
        wanted.update(prefix + "/client/" + p for p in ("src/lib.rs", "Cargo.lock", "Cargo.toml"))
    wanted.update(p["file"] for p in data["patches"] if p["file"])
    return wanted


def validate_record(group, name, files):
    data = validate(json.loads(files["report.json"]))
    require(
        data["evidence_version"] == 3 and data["package"] == name and data["source_only"],
        "unexpected source study",
    )
    if group == "bounded":
        bounded.inspect(data)
    else:
        (p,) = data["profiles"]
        observed = (len(p["controls"]), int(p["passed"]), int(p["failed"]), int(p["unresolved"]))
        require(
            p["ordinary_complete"]
            and observed == EXPECTED[name]
            and len(data["patches"]) == 1
            and data["patches"][0]["file"] == "rollback-1.patch",
            "wrong historical partition",
        )
    require(set(files) == checked_files(data), "unexpected, missing or unrelated file")
    for path, text in files.items():
        safe(path, text.encode())
    for patch in data["patches"]:
        require(files[patch["file"]] == patch["diff"], "different patch")
    (p,) = data["profiles"]
    for a in data["projects"][0]["attempts"]:
        prefix = "cases/p1-1/" + a["side"] + "/"
        require(
            files[prefix + "client/Cargo.toml"] == p["manifest"]
            and files[prefix + "client/Cargo.lock"] == p["lock"]
            and files[prefix + "client/src/lib.rs"] == p["caller"]
            and sum(len(files[prefix + "api/" + k].encode()) for k in a["files"]) == a["bytes"],
            "changed Cargo reproduction",
        )
    return data


def capture(source, dest, cache):
    """Record a finished run only after checking source snapshots against the pins."""
    records = {}
    for group, name, versions in cases():
        path = source / group / name
        upstream = source / group / "sources"
        snapshots = []
        for pin in bounded.pins(name, versions):
            history.materialize(pin, cache, directory=upstream)
            snapshots.append(upstream / f"{name}-{pin['version']}")
        verify_sources(path, *snapshots, False)
        raw = snapshot(path)
        wanted = checked_files(json.loads(raw["report.json"]))
        files = {key: raw[key].decode() for key in wanted}
        validate_record(group, name, files)
        for pin, root in zip(bounded.pins(name, versions), snapshots, strict=True):
            for file in root.iterdir():
                if file.name.startswith(("LICENSE", "NOTICE", "COPYING")) and file.is_file():
                    files[f"licenses/{pin['version']}/{file.name}"] = file.read_bytes().decode()
        records[f"{group}/{name}"] = files
    freeze = dict(origin=ORIGIN, studies=records)
    validate_all(freeze)
    packed = lzma.compress(encode(freeze).encode(), preset=6)
    dest.parent.mkdir(exist_ok=True, parents=True)
    with dest.open("xb") as writer:
        writer.write(packed)
    with dest.with_name(dest.name + ".sha256").open("x") as writer:
        writer.write(f"{hashlib.sha256(packed).hexdigest()}  {dest.name}\n")
    print("Checked and froze", len(records), "source comparisons", len(packed), "bytes")


def validate_all(bundle):
    require(
        bundle["origin"] == ORIGIN
        and set(bundle["studies"]) == {f"{g}/{n}" for g, n, _ in cases()},
        "study inventory",
    )
    for group, name, versions in cases():
        files = bundle["studies"][f"{group}/{name}"]
        notices = [p for p in files if p.startswith("licenses/")]
        for v in versions:
            require(any(p.startswith(f"licenses/{v}/LICENSE") for p in notices), "missing license")
        for p in notices:
            safe(p, files[p].encode())
            require(
                len(PurePosixPath(p).parts) == 3
                and p.split("/")[1] in versions
                and p.split("/")[2].startswith(("LICENSE", "COPYING", "NOTICE")),
                "unrelated license",
            )
        validate_record(group, name, {p: v for p, v in files.items() if p not in notices})


def material():
    payload = DATA.read_bytes()
    require(
        DATA.with_name(DATA.name + ".sha256").read_text()
        == f"{hashlib.sha256(payload).hexdigest()}  {DATA.name}\n",
        "source archive hash",
    )
    stream = lzma.LZMADecompressor(memlimit=128 * 1024 * 1024)
    raw = stream.decompress(payload, max_length=32 * 1024 * 1024)
    require(stream.eof and not stream.unused_data, "oversized or invalid study archive")
    bundle = json.loads(raw)
    validate_all(bundle)
    return bundle["studies"]


def render(data):
    # Independent transcription of the static template. The builder also
    # invokes the actual release CLI and requires byte-for-byte agreement.
    web = ROOT / "src/web"
    page = (web / "isolate.html").read_text()
    for token, file in [
        ("__EXTRA_CSS__", "isolate.css"),
        ("__FONT__", "dm-sans.woff.b64"),
        ("__LICENSE__", "OFL.txt"),
        ("__SCRIPT__", "isolate.js"),
    ]:
        value = (web / file).read_text()
        page = page.replace(token, value.strip() if token == "__FONT__" else value)
    raw = encode(data).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return page.replace("__REPORT__", raw)


def index(records):
    page = (HERE / "gallery.html").read_text()
    for group in GROUPS:
        entries = []
        for name, row in GROUPS[group].items():
            key = f"{group}/{name}"
            data = json.loads(records[key]["report.json"])
            (p,) = data["profiles"]
            label = data["witness"]["diagnostic"]["code"]
            if group == "bounded":
                info = bounded.inspect(data)
                title = html.escape(info["declaration"])
                details = f"{info['edits']} edits · {info['checks']} Cargo checks"
            else:
                title = html.escape(data["edits"][data["patches"][0]["edits"][0]]["path"])
                details = f"{p['passed']} pass · {p['failed']} fail · {p['unresolved']} unresolved"
            state = "Verified rollback" if data["patches"] else "Masked failure"
            entries.append(
                f'<a class="entry" href="{key}/index.html"><span class="lib">{name}<small>{row[0]} → {row[1]}</small></span>'
                f'<span class="change"><code>{title}</code><small>{details}</small></span>'
                f'<span class="result"><b>{label}</b><small>{state}</small></span><span class="arrow" aria-hidden="true">↗</span></a>'
            )
        page = page.replace("__" + group.upper() + "__", "\n".join(entries))
    web = ROOT / "src/web"
    return page.replace("__FONT__", (web / "dm-sans.woff.b64").read_text().strip()).replace(
        "__LICENSE__", (web / "OFL.txt").read_text()
    )


def published(commit):
    records = material()
    files = {
        "index.html": index(records),
        "commit.txt": ensure(commit) + "\n",
        "study-source.txt": ORIGIN + "\n",
        "START.md": (HERE / "START.md").read_text(),
    }
    for license_name in ("LICENSE-APACHE", "LICENSE-MIT"):
        files[license_name] = (ROOT / license_name).read_text()
    for group, name, versions in cases():
        key = f"{group}/{name}"
        source = records[key]
        files.update({key + "/" + path: text for path, text in source.items()})
        files[key + "/index.html"] = render(json.loads(source["report.json"]))
        files[key + "/sources.json"] = (
            json.dumps(list(bounded.pins(name, versions)), indent=2) + "\n"
        )
    return {name: text.encode() for name, text in files.items()}


def verify_archive(archive, commit):
    expected = published(commit)
    with zipfile.ZipFile(archive) as src:
        require(len(src.infolist()) == len(expected), "wrong member count")
        for item in src.infolist():
            name = item.filename.removeprefix(NAME + "/")
            require(
                item.filename == NAME + "/" + name
                and name in expected
                and not stat.S_ISLNK(item.external_attr >> 16)
                and item.file_size == len(expected[name]),
                "unexpected file in source archive",
            )
            require(src.read(item) == expected.pop(name), f"different file {name}")
    require(not expected, "missing files")
    print("Verified all nine offline reports, projects, upstream notices and patches", flush=True)


def build(output, binary, commit):
    payload = published(commit)
    with tempfile.TemporaryDirectory(prefix="check viewer ") as tmp:
        base = Path(tmp)
        for group, name, _ in cases():
            key = f"{group}/{name}"
            root = base / key
            root.mkdir(parents=True)
            (root / "report.json").write_bytes(payload[key + "/report.json"])
            cli = root / "check.html"
            subprocess.run(
                [binary, "render", root, "--out", cli], capture_output=True, timeout=60, check=True
            )
            require(cli.read_bytes() == payload[key + "/index.html"], f"renderer changed for {key}")
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"{NAME}.zip"
    with zipfile.ZipFile(archive, "x") as z:
        for name, data in sorted(payload.items()):
            safe(name, data)
            info = zipfile.ZipInfo(f"{NAME}/{name}", (2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    verify_archive(archive, commit)
    print(archive)


def recheck(cache, compile_projects):
    for key, files in material().items():
        group, name = key.split("/")
        with tempfile.TemporaryDirectory(prefix="replay isolated case ") as tmp:
            root = Path(tmp).resolve()
            for path, text in files.items():
                target = root / path
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(text.encode())
            data = json.loads(files["report.json"])
            if compile_projects:
                replay(root, data)
            if cache:
                inputs = []
                for pin in bounded.pins(name, GROUPS[group][name][:2]):
                    history.materialize(pin, cache, directory=root / "sources")
                    inputs.append(root / f"sources/{name}-{pin['version']}")
                verify_sources(root, *inputs, compile_projects)
            profile = data["profiles"][0]
            print(
                key,
                "pass",
                profile["passed"],
                "fail",
                profile["failed"],
                "unresolved",
                profile["unresolved"],
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="action", required=True)
    freeze = action.add_parser("freeze")
    freeze.add_argument("root", type=Path)
    freeze.add_argument("--cache", type=Path, required=True)
    freeze.add_argument("--dest", type=Path, default=DATA)
    make = action.add_parser("build")
    make.add_argument("--out", type=Path, default=ROOT / "dist")
    make.add_argument("--binary", type=Path, default=ROOT / "target/release/branchline")
    verify = action.add_parser("verify")
    verify.add_argument("archive", type=Path)
    verify.add_argument("commit")
    check = action.add_parser("check")
    check.add_argument(
        "--cache",
        type=Path,
        help="also reconstruct both pinned input trees and check rollback identity",
    )
    check.add_argument(
        "--replay",
        action="store_true",
        help="compile the trusted archived projects including semver's build script",
    )
    args = parser.parse_args()
    if args.action == "freeze":
        capture(args.root, args.dest, args.cache)
    elif args.action == "build":
        build(
            args.out,
            args.binary.resolve(),
            subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        )
    elif args.action == "verify":
        verify_archive(args.archive, args.commit)
    else:
        recheck(args.cache, args.replay)
