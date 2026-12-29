"""Search the historical sparse index for compatible releases that stop contributing
a feature to a shared dependency, and consumers which may have relied on the union.
This is hypothesis generation. Only actual Cargo builds establish a break."""

import argparse
import gzip
import hashlib
import itertools
import json
import re
import tarfile
from collections import Counter, defaultdict
from pathlib import Path

TRACK = {
    "serde": {"derive", "rc"},
    "syn": {"full", "extra-traits", "visit", "visit-mut", "fold", "parsing", "printing", "derive"},
    "tokio": {
        "rt",
        "rt-multi-thread",
        "macros",
        "fs",
        "net",
        "process",
        "time",
        "sync",
        "signal",
        "io-util",
        "io-std",
        "full",
    },
    "futures-util": {"sink", "channel", "io", "async-await-macro"},
    "proc-macro2": {"span-locations"},
    "uuid": {"v4", "serde", "v5", "v7"},
    "rand": {"small_rng", "serde"},
    "tracing": {"attributes", "log"},
    "chrono": {"clock", "serde"},
    "bytes": {"serde"},
    "time": {"serde", "macros", "parsing", "formatting"},
    "indexmap": {"serde", "serde-1"},
    "serde_json": {"raw_value", "arbitrary_precision", "preserve_order"},
    "smallvec": {"serde", "union", "const_generics"},
    "parking_lot": {"serde", "send_guard", "arc_lock"},
    "bitflags": {"serde"},
    "url": {"serde"},
    "regex": {"unicode"},
    "once_cell": {"race", "parking_lot"},
    "log": {"std", "serde"},
    "http": {"std"},
    "prost": {"prost-derive", "derive"},
    "hashbrown": {"raw", "serde"},
    "itertools": {"use_std"},
    "clap": {"derive", "env", "cargo", "unicode", "wrap_help"},
    "nalgebra": {"serde-serialize"},
    "ndarray": {"serde", "rayon"},
    "num-bigint": {"serde", "rand"},
    "num-traits": {"libm"},
    "rayon": {"web_spin_lock"},
    "rust_decimal": {"serde", "maths"},
    "reqwest": {"json", "stream", "multipart", "blocking", "gzip", "cookies", "rustls-tls"},
    "hyper": {"client", "server", "tcp", "runtime", "stream", "http1", "http2", "full"},
    "tower": {"util", "limit", "timeout", "load", "retry", "full"},
    "tokio-stream": {"net", "sync", "io-util", "time", "fs"},
    "tokio-util": {"codec", "net", "io", "io-util", "rt", "time", "compat"},
    "tokio-tungstenite": {"connect", "handshake", "rustls-tls-native-roots"},
    "axum": {"macros", "ws", "multipart"},
    "crossbeam": {"crossbeam-channel"},
    "futures": {"thread-pool"},
    "async-std": {"attributes"},
    "nix": {"socket", "process", "signal", "fs", "term", "user", "net"},
    "winapi": {"winbase", "winuser", "fileapi", "errhandlingapi", "sysinfoapi", "handleapi"},
    "getrandom": {"js"},
    "thiserror": set(),
}
START = "2020-01-01"
END = "2026-01-01"
version = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
caret = re.compile(r"^\^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


def channel(v):
    return v[:1] if v[0] else v[:2] if v[1] else v


def admits(req, v):
    m = caret.fullmatch(req)
    if m is None:
        return False
    origin = tuple(int(q or "0") for q in m.groups())
    return v >= origin and channel(v) == channel(origin)


def edges(row):
    return [
        d
        for d in row["deps"]
        if d.get("kind") in (None, "normal") and not d.get("target") and not d.get("registry")
    ]


def graph(row):
    return {**row["features"], **row.get("features2", {})}


def flags(row):
    table = graph(row)
    queue = ["default"]
    active = set()
    while queue:
        v = queue.pop()
        if v in active:
            continue
        active.add(v)
        queue.extend(table.get(v, ()))
    return active


def chosen(d, active):
    key = d["name"]
    return (
        not d["optional"]
        or key in active
        or "dep:" + key in active
        or any(s.startswith(key + "/") for s in active)
    )


def pulls(d, active):
    name = d["name"]
    return set(d["features"]) | {
        s.split("/", 1)[1] for s in active if s.startswith((name + "/", name + "?/"))
    }


def union(row):
    active = flags(row)
    return {
        (d["name"], f)
        for d in edges(row)
        if d["name"] in TRACK and "package" not in d and chosen(d, active)
        for f in pulls(d, active)
        if f in TRACK[d["name"]]
    }


def exposed(row):
    fs = graph(row)
    hidden = {x[4:] for a in fs.values() for x in a if x.startswith("dep:")}
    implicit = {
        d["name"] for d in row["deps"] if d.get("optional") and d.get("kind") != "dev"
    } - hidden
    return set(fs) | implicit


def stable(data):
    last = {}
    for line in data.splitlines():
        row = json.loads(line)
        if row.get("yanked", False) or not row.get("pubtime") or row["pubtime"] >= END:
            continue
        match = version.fullmatch(row["vers"])
        if not match:
            continue
        key = tuple(map(int, match.groups()))
        last[key] = row
    return last


def info(r):
    return dict(
        package=r["name"],
        version=r["vers"],
        source="crates.io",
        sha256=r["cksum"],
        published=r["pubtime"],
    )


SNAPSHOT = "4a70fd703b7f5ed3b6b5b1fa505f1cd9bc9be5a4"
# Hash the package paths and file digests in archive order. Recompression
# changes the gzip hash without changing a single registry record.
CONTENT = "12b54e880d35b8779c42c66b45af4aabc0d0635d3d3d9e6dc4e92bd01c35f6ec"


def scan(archive):
    digest = hashlib.sha256()
    prefix = f"crates.io-index-{SNAPSHOT}/"
    count = lines = 0
    with (
        gzip.open(archive, "rb") as raw,
        tarfile.open(fileobj=raw, mode="r|", bufsize=512 * 1024) as src,
    ):
        for member in src:
            if not member.isfile():
                continue
            if not member.name.startswith(prefix):
                raise ValueError("unexpected registry snapshot")
            rel = member.name[len(prefix) :]
            if "/" not in rel:
                continue
            key = rel.rsplit("/", 1)[1]
            if not re.fullmatch(r"[0-9A-Za-z_+-]+", key):
                continue
            if len(key) <= 2:
                directory = str(len(key))
            elif len(key) == 3:
                directory = "3/" + key[0]
            else:
                directory = key[:2] + "/" + key[2:4]
            if directory + "/" + key != rel or member.size > 64 * 1024 * 1024:
                raise ValueError("unexpected index path or size")
            data = src.extractfile(member).read()
            if len(data) != member.size:
                raise ValueError("short file")
            digest.update(key.encode() + b"\0" + hashlib.sha256(data).digest())
            count += 1
            lines += data.count(b"\n")
            yield key, data
    if count != 428701 or lines != 4277704 or digest.hexdigest() != CONTENT:
        raise ValueError("registry contents changed")
    print("Verified", count, "package records and", lines, "versions", flush=True)


def changes(archive):
    results = defaultdict(list)
    dropped = Counter()
    lost = Counter()
    for _, data in scan(archive):
        if data.count(b"\n") < 2:
            continue
        series = stable(data)
        for a, b in itertools.pairwise(sorted(series)):
            before, after = series[a], series[b]
            if (
                channel(a) != channel(b)
                or not before["pubtime"] < after["pubtime"]
                or after["pubtime"] < START
            ):
                continue
            x, y = before, after
            if len(x["deps"]) > 250:
                continue
            delta = union(x) - union(y)
            removed = exposed(x) - exposed(y)
            if not delta and not removed:
                continue
            for name in delta:
                dropped[name] += 1
            for f in removed:
                lost[f] += 1
            results[x["name"]].append([info(x), info(y), sorted(delta), sorted(removed)])
    print(
        len(results),
        sum(map(len, results.values())),
        dropped.most_common(20),
        lost.most_common(15),
        flush=True,
    )
    return results


def per_client(change, req, r, dep, active, owners):
    a, b, drops, removed = change
    if r["pubtime"] >= b["published"]:
        return
    if not admits(req, tuple(map(int, a["version"].split(".")))):
        return
    if not admits(req, tuple(map(int, b["version"].split(".")))):
        return
    if dep.get("package", dep["name"]) == r["name"]:
        return
    for depname, f in drops:
        if depname in owners and r["name"] != depname:
            edge = owners[depname]
            if not chosen(edge, active) or f in pulls(edge, active):
                continue
            if not chosen(dep, active):
                continue
            yield "union", depname, f, edge["req"]
    for f in removed:
        if f in pulls(dep, active) and chosen(dep, active):
            yield "missing", "default", f, None
        else:
            if any(dep["name"] + k + f in vals for vals in graph(r).values() for k in ("/", "?/")):
                yield "missing", "select", f, None
            elif f in dep["features"] and dep["optional"]:
                yield "missing", "optional", f, None


def candidates(archive, updates):
    latest = {}
    for _, data in scan(archive):
        if b'"kind":"normal"' not in data:
            continue
        for r in stable(data).values():
            if r["pubtime"] < START:
                continue
            normal = edges(r)
            targets = [d for d in normal if d.get("package", d["name"]) in updates]
            if not targets:
                continue
            active = flags(r)
            owners = {d["name"]: d for d in normal if not d.get("package")}
            for dep in targets:
                api = dep.get("package", dep["name"])
                for change in updates[api]:
                    for cls, shared, f, shared_req in per_client(
                        change, dep["req"], r, dep, active, owners
                    ):
                        k = (cls, api, change[1]["version"], shared, f, r["name"])
                        if k not in latest or latest[k]["client"]["published"] < r["pubtime"]:
                            latest[k] = dict(
                                kind=cls,
                                before=change[0],
                                after=change[1],
                                client=info(r),
                                alias=dep["name"],
                                req=dep["req"],
                                shared=shared,
                                feature=f,
                                shared_req=shared_req,
                                defaults=dep.get("default_features"),
                                direct=sum(chosen(d, active) for d in normal),
                                flags=sorted(pulls(dep, active)),
                            )
    print(
        "targets",
        len(latest),
        Counter(k[0] for k in latest),
        Counter((k[0], k[3], k[4]) for k in latest).most_common(32),
    )
    return list(latest.values())


def ordered(rows):
    return sorted(
        rows,
        key=lambda r: (
            r["kind"],
            r["before"]["package"],
            r["before"]["version"],
            r["after"]["version"],
            r["shared"],
            r["feature"],
            r["client"]["package"],
            r["client"]["version"],
        ),
    )


def selection(rows):
    """Test all small default clients in the selected serde/derive sample."""
    return ordered(
        r
        for r in rows
        if r["kind"] == "union"
        and r["defaults"]
        and r["shared"] == "serde"
        and r["feature"] == "derive"
        and r["direct"] <= 9
    )


def checksum(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def inventory(updates, rows):
    return dict(
        snapshot=SNAPSHOT,
        contents=CONTENT,
        packages=428701,
        versions=4277704,
        changed_packages=len(updates),
        changes=sum(map(len, updates.values())),
        candidates=len(rows),
        kinds=dict(Counter(r["kind"] for r in rows)),
        records_sha256=checksum(ordered(rows)),
        selected=selection(rows),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("--out", type=Path, help="optionally save all candidate records to a new file")
    args = p.parse_args()
    transitions = changes(args.archive)
    pairs = candidates(args.archive, transitions)
    evidence = inventory(transitions, pairs)
    if args.out:
        with args.out.open("x") as f:
            print(json.dumps(ordered(pairs), sort_keys=True, indent=2), file=f)
    if evidence != json.loads(Path(__file__).with_name("selection.json").read_text()):
        raise ValueError("candidate inventory drift")
    print("Verified", len(pairs), "hypotheses and", len(evidence["selected"]), "selected checks")
