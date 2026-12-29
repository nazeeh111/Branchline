"""Check trusted witness projects with ordinary Cargo in fresh target directories."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from functools import lru_cache
from pathlib import Path

LIBRARY = {"lib", "rlib", "dylib", "proc-macro"}


def require(ok, explanation):
    if not ok:
        raise ValueError(explanation)


def signature(d):
    return (d["code"], d["message"], d["label"], tuple(d.get("trait_candidates", [])))


def trait_candidates(msg):
    names = []
    for child in msg.get("children", []):
        note = child["message"]
        if child["level"] == "note" and note.startswith("candidate #"):
            _, marker, trait = note.partition(" is defined in the trait `")
            if not marker or not trait.endswith("`"):
                return ()
            names.append(trait[:-1].split("::")[-1])
    return tuple(sorted(names))


@lru_cache(maxsize=1)
def host():
    info = subprocess.check_output([os.environ.get("RUSTC") or "rustc", "-vV"], text=True)
    return next(s.split(": ", 1)[1] for s in info.splitlines() if s.startswith("host: "))


def paths(folder, name):
    manifest = tomllib.loads((folder / "Cargo.toml").read_text())
    if "patch" in manifest:
        api = manifest["patch"]["crates-io"][name]
        client = (folder / manifest["dependencies"]["client"]["path"]).resolve()
    else:
        (api,) = [item for item in manifest["dependencies"].values() if item.get("package") == name]
        client = folder
    return (folder / api["path"]).resolve(), client


def library_key(event):
    target = event["target"]
    if LIBRARY.isdisjoint(target.get("kind", [])):
        return None
    return (
        Path(event["manifest_path"]).resolve(),
        target["name"],
        Path(target["src_path"]).resolve(),
    )


def library(package):
    targets = [
        (Path(package["manifest_path"]).resolve(), t["name"], Path(t["src_path"]).resolve())
        for t in package["targets"]
        if LIBRARY.intersection(t["kind"])
    ]
    require(len(targets) == 1, "expected one library target")
    return targets[0]


def normal(node, dest):
    return next(
        (
            edge
            for edge in node["deps"]
            if edge["pkg"] == dest["id"] and any(k["kind"] is None for k in edge["dep_kinds"])
        ),
        None,
    )


def project_units(tree, client_key, api_key, expected, meta, node):
    """Recover only depth-two normal artifacts underneath this specific client."""
    active = False
    clients = []
    direct = {}
    for raw in tree:
        name, sep, text = raw.removesuffix("|").rpartition("\t")
        require(sep and name and raw.endswith("|"), "unexpected Cargo tree format")
        flags = sorted(filter(None, text.split(",")))
        if name.startswith("1"):
            active = name == client_key
            if active:
                clients.append(flags)
        elif active and name.startswith("2"):
            direct.setdefault(name, []).append(flags)
    require(len(clients) == 1 and api_key in direct, "normal target edge is inactive")
    inputs = expected.get("project_features")
    if inputs is None:
        return {}
    require(clients == [inputs["client"]], "client features changed on replay")
    found = {}
    for record in inputs["normal"]:
        key = f"2{record['package']} v{record['version']}"
        require(direct.get(key) == [record["features"]], "recorded dependency feature mismatch")
        matches = [
            p
            for p in meta["packages"]
            if p["name"] == record["package"]
            and p["version"] == record["version"]
            and p["source"] == "registry+https://github.com/rust-lang/crates.io-index"
            and normal(node, p)
        ]
        require(
            len(matches) == 1 and matches[0]["id"] not in found, "ambiguous normal registry input"
        )
        found[matches[0]["id"]] = record["features"]
    return found


def resolve(cargo, folder, expected, flags, target, name, api_path, client_path):
    triple = host() if target == "host" else target
    meta = json.loads(
        cargo("metadata", "--format-version", "1", "--filter-platform", triple, *flags)
    )
    packages = {Path(p["manifest_path"]).resolve().parent: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    root, api, client = packages[folder], packages[api_path], packages[client_path]
    require(
        meta["resolve"]["root"] == root["id"]
        and root["name"] == "branchline_subject"
        and api["name"] == name,
        "wrong witness root or dependency",
    )
    edge = normal(nodes[client["id"]], api)
    require(edge is not None, "selected API package is not a direct library dependency")
    units = {}
    if expected.get("dependency_edge"):
        require(normal(nodes[root["id"]], client) is not None, "harness selects a different client")
        desc = f"{client['name']} {client['version']} -> {edge['name']} ({name} {api['version']})"
        require(desc == expected["dependency_edge"], "the replay changed the selected project edge")
        tree = (
            cargo(
                "tree",
                "--edges",
                "normal",
                "--target",
                triple,
                "--prefix",
                "depth",
                "--format",
                "{p}\t{f}|",
                "--no-dedupe",
                "--depth",
                "2",
                *flags,
            )
            .decode()
            .splitlines()
        )
        units = project_units(
            tree,
            f"1{client['name']} v{client['version']} ({client_path})",
            f"2{name} v{api['version']} ({api_path})",
            expected,
            meta,
            nodes[client["id"]],
        )
    else:
        require(client_path == folder, "unexpected external project")
    return library(root), library(client), library(api), units


def check(
    folder,
    run,
    target,
    name,
    diagnostic,
    target_dir,
    api_path,
    client_path,
    *,
    missing=None,
    locate=True,
):
    target_dir.mkdir()
    env = dict(
        os.environ,
        CARGO_TARGET_DIR=str(target_dir),
        CARGO_NET_OFFLINE="true",
        RUSTC_WRAPPER="",
        RUSTC_WORKSPACE_WRAPPER="",
        CARGO_ENCODED_RUSTFLAGS="",
        CARGO_TERM_COLOR="never",
    )
    for key in ("CARGO_BUILD_TARGET", "CARGO_BUILD_BUILD_DIR", "BRANCHLINE_COMPILER_REQUEST"):
        env.pop(key, None)

    def cargo(command, *args, code=0):
        proc = subprocess.run(
            ["cargo", command, "--locked", "--offline", *args],
            cwd=folder,
            capture_output=True,
            env=env,
            timeout=900,
        )
        require(
            proc.returncode == code,
            f"unexpected cargo {command} result {proc.returncode} at {folder}: {proc.stderr[-1400:]!r}",
        )
        require(
            b"internal compiler error" not in proc.stderr and b"signal:" not in proc.stderr,
            "compiler crash reported during replay",
        )
        return proc.stdout

    flags = ["--no-default-features"]
    if run["local"]:
        flags.extend(["--features", ",".join(run["local"])])
    root, client, api, units = resolve(
        cargo, folder, run, flags, target, name, api_path, client_path
    )
    if target != "host":
        flags.extend(["--target", target])
    passing = run["status"] == "pass"
    require(passing or run["status"] == "fail", "cannot replay an unknown run as a witness")
    raw = cargo("check", "--lib", "--message-format=json", *flags, code=0 if passing else 101)
    messages = [json.loads(line) for line in raw.splitlines() if line.startswith(b"{")]
    require(
        [m["success"] for m in messages if m["reason"] == "build-finished"] == [passing],
        "missing build completion or unexpected verdict",
    )
    if missing is not None:
        require(not passing, "deletion unexpectedly passed")
        sites = set()
        for item in messages:
            if item["reason"] != "compiler-message" or library_key(item) != api:
                continue
            msg = item["message"]
            if msg["level"] != "error":
                continue
            if (
                not msg.get("code")
                and not msg["spans"]
                and msg["message"].startswith("aborting due to ")
            ):
                continue
            require(
                (msg.get("code") or {}).get("code") == "E0599"
                and msg["message"].startswith(f"no method named `{missing}`"),
                "unexpected cause of upstream failure",
            )
            for span in msg["spans"]:
                if span["is_primary"]:
                    path = Path(span["file_name"])
                    if path.is_absolute():
                        path = path.relative_to(api_path)
                    sites.add((path, span["byte_start"], span["byte_end"]))
        require(sites, "no missing method diagnostics from the candidate")
        return sites
    artifacts = [m for m in messages if m["reason"] == "compiler-artifact"]
    for pkg, flags in units.items():
        require(
            [sorted(m["features"]) for m in artifacts if m["package_id"] == pkg and library_key(m)]
            == [flags],
            "missing or ambiguous dependency compiler artifact",
        )
    api_features = {tuple(sorted(m["features"])) for m in artifacts if library_key(m) == api}
    require(
        api_features == {tuple(sorted(run["resolved"]))},
        "selected dependency did not compile with the recorded features",
    )
    if passing:
        done = {library_key(m) for m in artifacts}
        require({client, root} <= done, "missing successful client or replay artifact")
        return
    expected = signature(diagnostic)
    observed = []
    for event in messages:
        if event["reason"] != "compiler-message" or library_key(event) != client:
            continue
        msg = event["message"]
        if msg["level"] == "error" and msg.get("code"):
            observed += [
                (
                    msg["code"]["code"],
                    msg["message"],
                    span.get("label") or "",
                    trait_candidates(msg) if diagnostic.get("trait_candidates") else (),
                )
                for span in msg["spans"]
                if span.get("is_primary")
                and (
                    not locate
                    or (
                        Path(span["file_name"]).name == diagnostic["file"]
                        and span["line_start"] == diagnostic["line"]
                        and span["column_start"] == diagnostic["column"]
                    )
                )
            ]
    require(expected in observed, f"downstream diagnostic changed: {observed[:5]}")


def witness_dir(root, path):
    witness = (root / path).resolve()
    require(witness.is_relative_to(root.resolve() / "witnesses"), "unexpected witness path")
    return witness


def replay(root, w, target, report, ci, *, reduced=False):
    witness = witness_dir(root, w["path"])
    plan = report["family"]["plan"]
    name = plan["package"]
    with tempfile.TemporaryDirectory(prefix="branchline-replay-") as t:
        for side in ("before", "after"):
            run = report["runs"][w[side]]
            folder = (witness / side).resolve()
            require(folder.parent == witness, "unexpected witness directory")
            api_path, client_path = paths(folder, name)
            if report.get("evidence_version", 1) >= 2:
                ri = next(
                    i for i, rev in enumerate(plan["revisions"]) if rev["id"] == run["revision"]
                )
                inputs = report["inputs"]
                require(
                    api_path == (root / inputs["revisions"][ri]).resolve(), "wrong API checkout"
                )
                client = inputs["clients"][ci]
                if client["project"] and not reduced:
                    require(
                        client_path == (root / client["project"]).resolve(),
                        "wrong downstream checkout",
                    )
                if client["source"] and not reduced:
                    manifest = tomllib.loads((folder / "Cargo.toml").read_text())
                    require(
                        (folder / manifest["lib"]["path"]).resolve()
                        == (root / client["source"]).resolve(),
                        "wrong library root",
                    )
            check(
                folder,
                run,
                target,
                name,
                w["diagnostic"],
                Path(t) / side,
                api_path,
                client_path,
                locate=not reduced,
            )


def byte_range(data, location):
    a, b = location["start"], location["end"]
    require(0 <= a < b <= len(data), "invalid source range")
    data[a:b].decode("utf-8")
    return a, b


def source_file(name):
    file = Path(name)
    require(
        file.parts and file.parts[0] == "src" and ".." not in file.parts and file.suffix == ".rs",
        "unexpected intervention path",
    )
    return file


def rename_source(candidate, cause, file, a, b):
    """Rebuild the coordinated identifier edits, with offsets in the original tree."""
    rename = cause["rename"]
    original = {file: (candidate / file).read_bytes()}
    method = rename["method"].encode()
    new_name = rename["replacement"].encode()
    ranges = {file: [(a, b)]}
    for call in rename["calls"]:
        path = source_file(call["file"])
        if path not in original:
            original[path] = (candidate / path).read_bytes()
        data = original[path]
        start, end = byte_range(data, call["range"])
        require(data[:start].count(b"\n") + 1 == call["line"], "incorrect call line")
        ranges.setdefault(path, []).append((start, end))
    edited = original.copy()
    for path, offsets in ranges.items():
        limit = len(original[path])
        for start, end in sorted(offsets, reverse=True):
            require(end <= limit and original[path][start:end] == method, "invalid rename site")
            edited[path] = edited[path][:start] + new_name + edited[path][end:]
            limit = start
    return original, edited


def check_derive(fragment, edit):
    """A named derive deletion may only remove the indicated traits and delimiters."""
    label = re.fullmatch(r"remove derived (Clone(?: and Copy)?) for (?:r#)?\w+", edit)
    require(label, "invalid derived implementation label")
    text = "".join(fragment.decode().split())
    attr = re.fullmatch(r"#\[derive\((.*)\)\]", text)
    if attr:
        names = attr[1].removesuffix(",")
    elif text.startswith(","):
        names = text[1:]
    elif text.endswith(","):
        names = text[:-1]
    else:
        raise ValueError("missing derive delimiter")
    allowed = ("Clone",) if label[1] == "Clone" else ("Clone,Copy", "Copy,Clone")
    require(names in allowed, "incorrect derived trait deletion")


def intervene(root, w, cause, report):
    """Reconstruct a specific intervention in a fresh disposable checkout."""
    require(report.get("evidence_version") == 2, "this archive predates replayable edit ranges")
    name = report["family"]["plan"]["package"]
    witness = witness_dir(root, w["path"])
    original, _ = paths(witness / "before", name)
    candidate, client = paths(witness / "after", name)
    file = source_file(cause["file"])
    source = (candidate / file).read_bytes()
    a, b = byte_range(source, cause["candidate_range"])
    require(
        (source[:a].count(b"\n") + 1, source[:b].count(b"\n") + 1)
        == (cause["first"], cause["last"]),
        "source range and attribution lines differ",
    )
    secondary = None
    if cause["edit"].startswith("remove derived "):
        check_derive(source[a:b], cause["edit"].split(" together with ", 1)[0])
    if cause.get("rename"):
        clean, edited = rename_source(candidate, cause, file, a, b)
    else:
        replacement = b""
        if cause["baseline_range"] is not None:
            baseline = (original / file).read_bytes()
            left, right = byte_range(baseline, cause["baseline_range"])
            replacement = baseline[left:right]
        clean = {file: source}
        edited = {file: source[:a] + replacement + source[b:]}
    if group := cause.get("linked"):
        cuts = []
        for site in group["sites"]:
            lft, rgt = byte_range(source, site["range"])
            require(
                (source[:lft].count(b"\n") + 1, source[:rgt].count(b"\n") + 1)
                == (site["first"], site["last"]),
                "dependent source lines differ",
            )
            check_derive(source[lft:rgt], "remove derived Clone for " + site["owner"])
            cuts.append((lft, rgt))

        def delete(ranges):
            text = source
            limit = len(source)
            for start, end in sorted(ranges, reverse=True):
                require(start < end <= limit, "overlapping derive ranges")
                text = text[:start] + text[end:]
                limit = start
            return {file: text}

        secondary = delete(cuts)
        edited = delete(cuts + [(a, b)])
    restorations = []
    if impl_set := cause.get("impl_set"):
        sites = impl_set["sites"]
        selections = []
        for site in sites:
            lo, hi = byte_range(source, site["range"])
            require(
                (source[:lo].count(b"\n") + 1, source[:hi].count(b"\n") + 1)
                == (site["first"], site["last"]),
                "wrong implementation lines",
            )
            fragment = source[lo:hi].decode().strip()
            header = fragment.partition("{")[0]
            require(
                re.search(r"\bimpl\b", header)
                and "".join(site["key"].split()) in "".join(header.split())
                and fragment.endswith("}"),
                "selected source is not the indicated implementation",
            )
            selections.append((lo, hi))

        def subset(keep):
            result = source
            limit = len(source)
            for i in range(len(selections) - 1, -1, -1):
                lo, hi = selections[i]
                require(0 <= lo < hi <= limit, "overlapping implementation ranges")
                if i != keep:
                    result = result[:lo] + result[hi:]
                limit = lo
            return {file: result}

        edited = subset(None)
        restorations = [
            (site["retained"], subset(i))
            for i, site in enumerate(sites)
            if site["retained"] is not None
        ]
    require(edited != clean, "no change to apply")
    with tempfile.TemporaryDirectory(prefix="branchline-edit-") as tmp:
        temp = Path(tmp).resolve()
        copy = temp / "candidate"
        shutil.copytree(
            candidate,
            copy,
            symlinks=True,
            ignore=shutil.ignore_patterns(".*", "work", "target", "dist", "node_modules"),
        )
        require(not any(p.is_symlink() for p in copy.rglob("*")), "symlinks in candidate copy")
        harness = temp / "client"
        (harness / "src").mkdir(parents=True)
        for filename in ["Cargo.lock", "src/lib.rs"]:
            shutil.copyfile(witness / "after" / filename, harness / filename)
        text = (witness / "after/Cargo.toml").read_text()
        manifest = tomllib.loads(text)
        if "patch" in manifest:
            api = manifest["patch"]["crates-io"][name]
            deps = [(manifest["dependencies"]["client"]["path"], client), (api["path"], copy)]
        else:
            api = manifest["dependencies"]["api"]
            deps = [(api["path"], copy)]
            client = harness
        for prev, current in deps:
            old = "path = " + json.dumps(prev, ensure_ascii=False)
            require(text.count(old) == 1, "ambiguous path in witness manifest")
            text = text.replace(old, "path = " + json.dumps(str(current), ensure_ascii=False))
        (harness / "Cargo.toml").write_text(text)
        if rename := cause.get("rename"):
            # Reproduce the blocked deletion before trusting the claimed list of callers.
            (deletion,) = [c for c in w["causes"] if c["intervention"] == rename["removed_run"]]
            left, right = byte_range(source, deletion["candidate_range"])
            (copy / file).write_bytes(source[:left] + source[right:])
            after = report["runs"][w["after"]]
            sites = check(
                harness,
                after,
                after["target"],
                name,
                w["diagnostic"],
                temp / "deletion",
                copy,
                client,
                missing=rename["method"],
            )
            wanted = set()
            for call in rename["calls"]:
                path = source_file(call["file"])
                start, end = byte_range(clean[path], call["range"])
                offset = right - left if path == file and start >= right else 0
                wanted.add((path, start - offset, end - offset))
            require(sites == wanted, "rename sites differ from compiler errors")
            (copy / file).write_bytes(source)
        steps = []
        if secondary is not None:
            steps.append(("linked-control", clean, secondary))
        steps.extend(
            [
                ("control", secondary or clean, clean),
                ("intervention", clean, edited),
                ("restored", edited, clean),
            ]
        )
        prior = clean
        for index, variant in restorations:
            steps.append((index, prior, variant))
            prior = variant
        for step, prior, wanted in steps:
            for path, content in wanted.items():
                require(
                    (copy / path).read_bytes() == prior[path], "source drift during intervention"
                )
                if prior[path] != content:
                    (copy / path).write_bytes(content)
            if isinstance(step, int):
                expected = report["runs"][step]
                step = f"retained-{step}"
            else:
                expected = report["runs"][
                    cause["linked"]["control"] if step == "linked-control" else cause[step]
                ]
            check(
                harness,
                expected,
                expected["target"],
                name,
                w["diagnostic"],
                temp / step,
                copy,
                client,
            )
            for path, content in wanted.items():
                require((copy / path).read_bytes() == content, "unexpected source mutation")


def verify_repair(root, w, report):
    """Reconstruct one downstream edit and independently rerun its five controls."""
    edit = w["repair"]
    name = report["family"]["plan"]["package"]
    witness = witness_dir(root, w["path"])
    file = source_file(edit["file"])
    api, client = paths(witness / "after", name)
    source = (client / file).read_bytes()
    left, right = byte_range(source, edit["range"])
    require(
        source[left:right] == edit["original"].encode()
        and source[:left].count(b"\n") + 1 == edit["line"]
        and source.endswith(b"\n")
        and b"\r" not in source,
        "unexpected repair expression",
    )
    patched = source[:left] + edit["replacement"].encode() + source[right:]
    # Require an exact, single-file unified diff even if the presentation
    # artifact was replaced without changing the machine-readable evidence.
    start = max(1, edit["line"] - 3)
    lines = source.split(b"\n")[:-1]
    end = min(len(lines), edit["line"] + 3)
    region = f"{start},{end - start + 1}"
    diff = f"--- a/{file}\n+++ b/{file}\n@@ -{region} +{region} @@\n".encode()
    for n in range(start, end + 1):
        if n == edit["line"]:
            diff += b"-" + lines[n - 1] + b"\n+" + patched.split(b"\n")[n - 1] + b"\n"
        else:
            diff += b" " + lines[n - 1] + b"\n"
    artifact = witness / "repair.patch"
    require(not artifact.is_symlink() and artifact.read_bytes() == diff, "repair patch drift")
    with tempfile.TemporaryDirectory(prefix="branchline-repair-") as tmp:
        temp = Path(tmp).resolve()
        copy = temp / "client"
        shutil.copytree(
            client,
            copy,
            symlinks=True,
            ignore=shutil.ignore_patterns(".*", "work", "target", "dist", "node_modules"),
        )
        require(not any(p.is_symlink() for p in copy.rglob("*")), "symlink in repaired client")
        side_paths = {}
        for side in ("before", "after"):
            folder = witness / side
            api, selected = paths(folder, name)
            require(selected == client, "repair changed clients")
            harness = temp / side
            (harness / "src").mkdir(parents=True)
            for filename in ["Cargo.lock", "src/lib.rs"]:
                shutil.copyfile(folder / filename, harness / filename)
            text = (folder / "Cargo.toml").read_text()
            manifest = tomllib.loads(text)
            for prior, wanted in [
                (manifest["dependencies"]["client"]["path"], copy),
                (manifest["patch"]["crates-io"][name]["path"], api),
            ]:
                old = "path = " + json.dumps(prior, ensure_ascii=False)
                require(text.count(old) == 1, "ambiguous path in repair manifest")
                text = text.replace(old, "path = " + json.dumps(str(wanted), ensure_ascii=False))
            (harness / "Cargo.toml").write_text(text)
            side_paths[side] = (harness, api)
        for i, side in enumerate(["before", "after", "before", "after", "after"]):
            harness, api = side_paths[side]
            if i == 2:
                subprocess.run(
                    ["git", "apply", "--no-index", "--whitespace=nowarn", artifact],
                    check=True,
                    cwd=copy,
                    timeout=30,
                )
            if i == 4:
                (copy / file).write_bytes(source)
            expected = patched if i in (2, 3) else source
            require((copy / file).read_bytes() == expected, "incorrect patch application")
            run = report["runs"][edit["checks"][i]]
            check(harness, run, run["target"], name, w["diagnostic"], temp / str(i), api, copy)
            require((copy / file).read_bytes() == expected, "repair source changed during check")
