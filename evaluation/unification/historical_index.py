"""Read the exact crates.io index update and verify both historical Git trees."""

import gzip
import hashlib
import json
import re
import tarfile
from pathlib import Path, PurePosixPath

from resolve import require

PINS = json.loads(Path(__file__).with_name("publications.json").read_text())


def index_path(key):
    if len(key) < 3:
        return f"{len(key)}/{key}"
    if len(key) == 3:
        return f"3/{key[0]}/{key}"
    return f"{key[:2]}/{key[2:4]}/{key}"


def object_id(kind, data):
    # Git's object identifiers identify the historical index trees. Individual
    # changed files and all downloaded crates have separate SHA-256 checksums.
    return hashlib.sha1(kind + b" " + str(len(data)).encode() + b"\0" + data).digest()


def tree_id(nodes):
    entries = []
    for name, node in nodes.items():
        key = name.encode()
        if isinstance(node, dict):
            mode, oid = b"40000", tree_id(node)
            order = key + b"/"
        else:
            mode, oid = node
            order = key
        entries.append((order, mode + b" " + key + b"\0" + oid))
    return object_id(b"tree", b"".join(v for _, v in sorted(entries)))


def restore(archive, dest, before, after, pin=None, *, parent_file=None):
    # The tarball is streamed. Only canonical index entries become files.
    api = after["package"]
    if pin is None:
        pin = PINS[api]
    path = pin["path"]
    prefix = f"crates.io-index-archive-{pin['after']['commit']}/"
    nodes = {}
    pending = None
    versions = packages = 0
    with (
        gzip.open(archive, "rb") as raw,
        tarfile.open(fileobj=raw, mode="r|", bufsize=512 * 1024) as tar,
    ):
        for item in tar:
            if item.isdir():
                continue
            require(
                item.isfile() and item.name.startswith(prefix) and item.size <= 64 * 1024 * 1024,
                "unexpected snapshot member",
            )
            rel = item.name[len(prefix) :]
            member = PurePosixPath(rel)
            require(
                not member.is_absolute() and ".." not in member.parts and str(member) == rel,
                "invalid archive path",
            )
            branch = nodes
            for component in member.parts[:-1]:
                branch = branch.setdefault(component, {})
            key = member.name
            require(key not in branch, "duplicate index file")
            data = tar.extractfile(item).read()
            require(len(data) == item.size, "short historical registry file")
            mode = b"100755" if item.mode & 0o111 else b"100644"
            branch[key] = (mode, object_id(b"blob", data))
            if not re.fullmatch(r"[0-9a-z_+-]+", key) or index_path(key) != rel:
                continue
            if rel == path:
                require(key == api and pending is None, "ambiguous upstream entry")
                lines = data.splitlines(keepends=True)
                lines.pop()
                previous = parent_file.read_bytes() if parent_file else b"".join(lines)

                # Some index updates added a publication timestamp to all earlier
                # lines. Require the exact old bytes as well as unchanged records.
                def clean(line):
                    r = json.loads(line)
                    r.pop("pubtime", None)
                    return r

                require(
                    list(map(clean, previous.splitlines())) == list(map(clean, lines)),
                    "publication also changed other versions",
                )
                for side, file, expected in (("before", previous, before), ("after", data, after)):
                    record = json.loads(file.splitlines()[-1])
                    require(
                        record["name"] == api
                        and record["vers"] == expected["version"]
                        and record["cksum"] == expected["sha256"]
                        and not record["yanked"]
                        and hashlib.sha256(file).hexdigest() == pin[side]["file_sha256"],
                        "historical release metadata drift",
                    )
                pending = (branch, mode, previous, data)
                data = previous
            target = dest / "index" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as fp:
                fp.write(data)
            versions += len(data.splitlines())
            packages += 1
    require(pending is not None, "missing index update")
    branch, mode, previous, added = pending
    tree = tree_id(nodes).hex()
    require(tree == pin["after"]["tree"], f"updated Git tree differs: {tree}")
    branch[api] = (mode, object_id(b"blob", previous))
    parent = tree_id(nodes).hex()
    require(parent == pin["before"]["tree"], f"parent Git tree differs: {parent}")
    return added, dict(packages_before=packages, versions_before=versions, **pin)


def advance(registry, added, proof):
    target = registry / "index" / proof["path"]
    target.write_bytes(added)
    require(
        hashlib.sha256(target.read_bytes()).hexdigest() == proof["after"]["file_sha256"],
        "incorrect registry transition",
    )
