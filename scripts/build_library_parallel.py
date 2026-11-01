#!/usr/bin/env python3
"""Build the library .blend with the unit import SPLIT ACROSS BLENDER PROCESSES (FINDINGS 9H.53).

The import is the whole cost of the library build - the material catalogue takes about five seconds
and each unit costs 0.1-0.8s inside Blender's glTF importer, which is single-threaded - so the one
lever that shortens it is running several Blender processes at once.  Each process imports its own
slice of the units into its own .blend, and a final merge appends them into one library
(`blender_make_library.py --append`).

    python3 build_library_parallel.py                        # jobs = half the cores, merged
    python3 build_library_parallel.py --jobs 6 --pack
    python3 build_library_parallel.py --jobs 1               # exactly the single-process build

Everything else is passed straight through to blender_make_library.py, so `--filter`, `--limit` and
`--pack` mean the same thing here.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dump', default=str(Path.home() / 'Documents/Coding/Gauntlet-Export'))
    ap.add_argument('--out', default=str(Path.home() / 'Documents/Coding/Gauntlet-Export' /
                                         'Gauntlet-Library.blend'))
    ap.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 4) // 2))
    ap.add_argument('--blender', default=os.environ.get('BLENDER', 'blender'))
    ap.add_argument('--pack', action='store_true')
    ap.add_argument('--filter', default=None)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--keep', action='store_true', help='keep the per-slice .blend files')
    args = ap.parse_args()

    script = HERE / 'blender_make_library.py'
    dump = str(Path(args.dump).expanduser())
    out = Path(args.out).expanduser()
    jobs = max(1, args.jobs)
    tmp = Path(tempfile.mkdtemp(prefix='gauntlet-library-'))
    extra = ['--dump', dump]
    if args.pack:
        extra.append('--pack')
    if args.filter:
        extra += ['--filter', args.filter]
    if args.limit:
        extra += ['--limit', str(args.limit)]

    def one(k: int) -> tuple[int, float, str]:
        slice_blend = tmp / ('slice_%d_of_%d.blend' % (k, jobs))
        cmd = [args.blender, '--background', '--python', str(script), '--'] + extra + [
            '--slice', '%d:%d' % (k, jobs), '--out', str(slice_blend),
            '--report', str(tmp / ('slice_%d.report.txt' % k))]
        t0 = time.time()
        log = tmp / ('slice_%d.log' % k)
        with open(log, 'w') as fh:
            rc = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT)
        return k, time.time() - t0, str(slice_blend if k < jobs else '')

    print('library: %d slice(s), %d blender job(s) each importing its own units' % (jobs, jobs))
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(one, range(jobs)))
    for k, secs, blend in sorted(results):
        print('   slice %d/%d  %.1fs  %s' % (k + 1, jobs, secs, blend))
    slices = [b for _k, _s, b in sorted(results) if b]
    print('slices done in %.1fs; merging %d file(s) into %s' % (time.time() - t0, len(slices), out))

    merge = [args.blender, '--background', '--python', str(script), '--',
             '--dump', dump, '--out', str(out)]
    for b in slices:
        merge += ['--append', b]
    t1 = time.time()
    rc = subprocess.call(merge)
    print('merge %.1fs; total %.1fs; rc=%d' % (time.time() - t1, time.time() - t0, rc))
    # THE DETAILS LIVE IN THE SLICE REPORTS (every skipped object and every missing material name is in
    # there), so they are folded into the final report instead of being lost with the temp directory.
    if rc == 0:
        try:
            base = out.with_suffix('.report.txt')
            with open(base, 'a') as dst:
                dst.write('\n\nPER-SLICE DETAIL\n%s\n' % ('=' * 22))
                for k in range(jobs):
                    part = tmp / ('slice_%d.report.txt' % k)
                    if not part.exists():
                        continue
                    dst.write('\n--- slice %d of %d ---\n' % (k + 1, jobs))
                    dst.write(part.read_text())
            print('report: %s (with every per-slice detail appended)' % base)
        except Exception as exc:
            print('could not append the slice reports: %s' % exc)
    if rc == 0 and not args.keep:
        for f in tmp.glob('*'):
            f.unlink()
        tmp.rmdir()
    else:
        print('slices kept in %s' % tmp)
    return rc


if __name__ == '__main__':
    sys.exit(main())
