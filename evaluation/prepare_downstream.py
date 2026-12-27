#!/usr/bin/env python3
"""Build two manifest-only migration experiments. Rust sources stay byte-identical."""
from pathlib import Path
import shutil
import tomllib
from fetch import HERE, tree


def prepare(version):
    src = HERE / 'corpus' / ('serde_json-' + version)
    dest = HERE / 'corpus' / ('serde_json-migration-' + version)
    original = (src / 'Cargo.toml').read_text()
    if original.count('"0.4.3"') != 1:
        raise ValueError('unexpected itoa requirement')
    # The upstream version requirement normally prevents the major upgrade.
    # Use an explicit compatibility window only in this migration control.
    proposed = original.replace('"0.4.3"', '">=0.4.3, <=1.0.1"')
    if version == '1.0.39':
        proposed = proposed.replace('ryu = "0.2"', 'ryu = { version = "0.2", path = "../ryu-0.2.8" }')
    assert tomllib.loads(proposed)['package'] == tomllib.loads(original)['package']
    if not dest.exists():
        shutil.copytree(src, dest)
        (dest / 'Cargo.toml').write_text(proposed)
    original_files, copy_files = tree(src), tree(dest)
    original_files.pop('Cargo.toml')
    copy_files.pop('Cargo.toml')
    if original_files != copy_files or (dest / 'Cargo.toml').read_text() != proposed:
        raise ValueError('unexpected local differences in downstream experiment')
    print(version, 'verified', len(copy_files), 'unchanged files')


if __name__ == '__main__':
    for v in ('1.0.39', '1.0.72'):
        prepare(v)
