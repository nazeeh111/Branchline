#!/usr/bin/env python3
"""Decode only the query events of measureme v9. Fail closed on format drift.
Format reference: github.com/rust-lang/measureme/{measureme,decodeme}/src
"""
from collections import Counter
import json
from pathlib import Path
import re
import struct
import sys


def events(path):
    data = memoryview(path.read_bytes())
    if data[:8] != b'MMPD\x09\0\0\0':
        raise ValueError(f'{path}: expected measureme v9')
    streams = [bytearray() for _ in range(3)]
    p = 8
    while p < len(data):
        tag, length = struct.unpack_from('<BI', data, p)
        p += 5
        if tag >= 3 or not length or length + p > len(data):
            raise ValueError('bad measureme page')
        streams[tag].extend(data[p:p+length])
        p += length
    for s, magic in zip(streams, [b'MMES', b'MMSD', b'MMSI']):
        if s[:8] != magic + b'\x09\0\0\0':
            raise ValueError(f'invalid stream {s[:8]}')
    evt, table, index = streams
    addresses = dict(struct.iter_unpack('<QQ', memoryview(index)[8:]))
    seen = {}

    def text(uid, depth=0):
        if uid in seen:
            return seen[uid]
        if depth > 64:
            raise ValueError('cyclic profile string')
        if uid < 100_000_003 and uid not in addresses:
            return '<unmapped>'
        pos = uid - 100_000_003 if uid >= 100_000_003 else addresses[uid]
        pieces = []
        while True:
            n = pos
            while table[n] not in (254, 255):
                n += 1
            pieces.append(table[pos:n].decode())
            if table[n] == 255:
                break
            pieces.append(text(struct.unpack_from('<Q', table, n+1)[0], depth+1))
            pos = n + 9
        seen[uid] = ''.join(pieces)
        return seen[uid]

    for kind, query in struct.iter_unpack('<QQ16x', memoryview(evt)[8:]):
        event = text(kind)
        if event in ('Query', 'QueryCacheHit', 'IncrementalLoadResult'):
            yield event, text(query)


def summarize(root):
    report = json.loads((root / 'report.json').read_text())
    result = []
    for run in report['runs']:
        if not run['wrapper']:
            continue
        files = list((root / 'profiles' / str(run['id'])).glob('*.mm_profdata'))
        if len(files) != 1:
            raise ValueError(f"expected exactly one profile for {run['id']}, found {len(files)}")
        counts = Counter()
        item_queries = Counter()
        for kind, key in events(files[0]):
            label = key.partition('\x1e')[0]
            counts[kind] += 1
            if '<unmapped>' in key:
                counts['unmapped_' + kind] += 1
            item = re.search(r'::__bl_q(\d+)(?:\)|$)', key)
            if item:
                item_queries[(int(item[1]), label, kind)] += 1
        requested = set(run['items'])
        observed = {q for q, _, _ in item_queries}
        if not observed <= requested:
            raise ValueError(f'unexpected compiler item in run {run["id"]}')
        if run['status']=='pass':
            for q in requested:
                if sum(item_queries.get((q, kind, 'Query'), 0) for kind in ('typeck','typeck_root')) != 1:
                    raise ValueError(f'expected one typeck provider for q{q} in run {run["id"]}: {item_queries}')
        result.append(dict(run=run['id'], counts=dict(counts), queries=[
            dict(item=i, query=q, event=e, count=n) for (i,q,e), n in sorted(item_queries.items())
        ]))
    if not result:
        raise ValueError('no wrapper profiles')
    return result


if __name__ == '__main__':
    print(json.dumps(summarize(Path(sys.argv[1])), indent=2))
