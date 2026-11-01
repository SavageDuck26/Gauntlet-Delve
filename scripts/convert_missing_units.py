#!/usr/bin/env python3
"""Convert every dumped unit that has no GLB yet, so the library builder has geometry for all of them.

The dump (`export_all_resources.py --convert`) converted most units but not all: 1,083 of 1,784 have a
GLB under `view/glb/named/`.  This walks the dump's own index, runs `unit_to_gltf.py` for each missing
unit (with its `.bones` when the dump has one), and reports what converted and what did not.  It is
idempotent: anything that already has a GLB is skipped, so it is safe to re-run after another export.

    python3 convert_missing_units.py [--dump ~/Documents/Coding/Gauntlet-Export] [--jobs 4]
"""
from __future__ import annotations

import argparse
import csv
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dump', default=str(Path.home() / 'Documents/Coding/Gauntlet-Export'))
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--limit', type=int, default=0)
    args = ap.parse_args()
    dump = Path(args.dump).expanduser()
    index = dump / 'index.tsv'
    if not index.exists():
        print('no index.tsv in %s' % dump)
        return 1
    out_root = dump / 'view' / 'glb' / 'named'
    rows = [r for r in csv.DictReader(open(index), delimiter='\t') if r['type'] == 'unit']
    todo = []
    for r in rows:
        src = dump / r['path']
        if not src.exists():
            continue
        rel = r['name'] if r['name'] else 'unit/%s' % r['name_hash']
        dst = out_root / (rel + '.glb')
        if dst.exists():
            continue
        bones = src.with_suffix('.bones')
        todo.append((src, bones if bones.exists() else None, dst))
    print('units: %d in the index, %d still need a GLB' % (len(rows), len(todo)))
    if args.limit:
        todo = todo[:args.limit]
    ok = 0
    failed = []

    def convert(job):
        src, bones, dst = job
        dst.parent.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(HERE / 'unit_to_gltf.py'), str(src)]
        cmd += [str(bones)] if bones else []
        cmd += [str(dst)]
        p = subprocess.run(cmd, capture_output=True, text=True)
        return (src, dst, p.returncode, (p.stderr or p.stdout or '').strip().splitlines()[-1:])

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for i, (src, dst, rc, tail) in enumerate(pool.map(convert, todo), 1):
            if rc == 0 and dst.exists():
                ok += 1
            else:
                failed.append((src.name, rc, tail))
            if i % 100 == 0:
                print('   %d / %d  (%d ok, %d failed)' % (i, len(todo), ok, len(failed)))
    print('converted %d of %d;  %d failed' % (ok, len(todo), len(failed)))
    for name, rc, tail in failed[:15]:
        print('   FAIL %-46s rc=%d %s' % (name, rc, tail))
    return 0


if __name__ == '__main__':
    sys.exit(main())
