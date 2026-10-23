#!/usr/bin/env python3
"""
Shader chains, scoped by body size (FINDINGS 60.14).

`generators/shader_chains.py` enumerates every sorted flag subset for every
technique, which is now a 3.85 GB candidate file - too big to be useful.  Two facts
make it enumerable again:

  * each technique has its own body-size band (`base` 68k-131k, `billboard` 25k-43k,
    `gui` 5k-7k, `filter` 3.5k-7.5k ...), so an unresolved shader's *size* says which
    technique it almost certainly is;
  * within `base` - the biggest family, 423 samples - mean size rises monotonically
    with the flag count (1:68.6k, 2:71.0k, 3:74.4k ... 9:131.4k), so the size also
    predicts how many flags the chain has.

So for every unresolved shader: take the technique whose size band contains it,
predict the flag count from that technique's own (count -> mean size) table, then
enumerate the sorted subsets of that length drawn from the flags that technique is
most often seen with.  Candidates are hashed in-process and any hit is written to
stdout as `hash<TAB>name`, ready to append to matches.tsv.

    python3 hunt_shader_subsets.py [--top 20] [--tolerance 0.15] [--write]
"""
import argparse
import collections
import csv
import itertools
import json
import math
import pathlib
import statistics
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from hunt_unit_textures import murmur                                # noqa: E402

MANIFEST = HERE.parent / "Data" / "bundle_manifest"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=20,
                    help='flags per technique to draw subsets from (default 20)')
    ap.add_argument('--tolerance', type=float, default=0.15,
                    help='allowed size error when matching a flag count')
    ap.add_argument('--extra-flags', default=None,
                    help='file of flags to add to every pool - the render_config '
                         'shader_pass_flags live here (FINDINGS 60.14)')
    ap.add_argument('--out', default=None,
                    help='write the candidates here instead of hashing them locally; '
                         'then feed the file to the GPU with '
                         './target/release/hashcracker crack --gpu --candidates FILE')
    ap.add_argument('--write', action='store_true', help='append hits to matches.tsv')
    ap.add_argument('--max-combos', type=int, default=20_000_000,
                    help='skip a (technique, flag-count) pair whose subset count '
                         'exceeds this.  A widened pool explodes: C(130, 6) is 5.6e9 '
                         'for ONE pair, and on 2026-10-23 this script grew to 30 GB '
                         'of strings and the kernel killed the box - heavier is not '
                         'better (FINDINGS 61.14/61.15)')
    args = ap.parse_args()
    extra = set()
    if args.extra_flags:
        extra = {l.strip() for l in pathlib.Path(args.extra_flags).read_text().splitlines()
                 if l.strip()}
        print(f'extra flags: {len(extra)}', flush=True)

    ov = json.loads((HERE.parent / "Data" / "resource_name_overlay.json").read_text())
    rows = list(csv.DictReader((MANIFEST / '04_bundle_resources.csv').open(
        newline='', encoding='utf-8', errors='replace')))

    flags_of = collections.defaultdict(collections.Counter)
    size_of_k = collections.defaultdict(lambda: collections.defaultdict(list))
    bands = collections.defaultdict(list)
    unres = {}
    for r in rows:
        if r['type'] != 'shader_library':
            continue
        n = r.get('name') or ov.get(r['name_hash'].lower())
        size = int(r['body_size'])
        if n and ':' in n:
            tech, flags = n.split(':')[0], n.split(':')[1:]
            flags_of[tech].update(flags)
            size_of_k[tech][len(flags)].append(size)
            bands[tech].append(size)
        elif not n and size > 200:                      # skip 32-byte stub entries
            unres[int(r['name_hash'], 16)] = size

    print(f'techniques {len(bands)}   unresolved shaders {len(unres)}', flush=True)
    table = {}
    for tech, kk in size_of_k.items():
        table[tech] = {k: statistics.mean(v) for k, v in kk.items() if len(v) >= 2}
    for tech in sorted(table, key=lambda t: -len(bands[t]))[:6]:
        band = (min(bands[tech]), max(bands[tech]))
        print(f'  {tech:22s} band {band[0]:>7,}-{band[1]:>7,}  '
              f'{len(table[tech])} flag-count samples')

    tested = 0
    hits = []
    skipped = 0
    skipped_pairs = 0
    out_fh = pathlib.Path(args.out).open('w') if args.out else None
    try:
        for h, size in sorted(unres.items(), key=lambda kv: kv[1]):
            for tech, band in bands.items():
                lo, hi = min(band), max(band)
                if not (lo * (1 - args.tolerance) <= size <= hi * (1 + args.tolerance)):
                    continue
                tab = table.get(tech)
                if not tab:
                    continue
                k = min(tab, key=lambda k: abs(tab[k] - size))
                if abs(tab[k] - size) / max(1, size) > args.tolerance:
                    continue
                pool = sorted(set(f for f, _c in flags_of[tech].most_common(args.top))
                              | extra)
                for kk in {k - 1, k, k + 1}:
                    if kk < 0 or kk > len(pool):
                        continue
                    # A widened pool makes the subset count explode: C(130, 6) is
                    # 5.6e9 for ONE (technique, flag-count).  Bound it and say what
                    # was left on the table instead of growing until the kernel
                    # kills the process.
                    n = math.comb(len(pool), kk)
                    if n > args.max_combos:
                        skipped += n
                        skipped_pairs += 1
                        continue
                    try:
                        for combo in itertools.combinations(pool, kk):
                            name = f'{tech}:' + ':'.join(combo)
                            tested += 1
                            if out_fh:
                                out_fh.write(name + '\n')
                            elif murmur(name) == h:
                                hits.append((h, name))
                                print(f'  HIT {h:016x}  {name}', flush=True)
                    except MemoryError:      # belt and braces
                        skipped += n
                        skipped_pairs += 1
            if out_fh and tested % 500000 < 50000:
                print(f'  ... {h:016x}  written {tested:,}', flush=True)
    finally:
        if skipped_pairs:
            print(f'skipped {skipped_pairs} (technique, flag-count) pairs over the '
                  f'{args.max_combos:,} cap = {skipped:,} combinations not enumerated')
        if out_fh:
            out_fh.close()
    if out_fh:
        print(f'\nwrote {tested:,} candidates to {args.out}')
        print('now hash them on the GPU:')
        print(f'  ./target/release/hashcracker crack --gpu --targets data/vocab/targets_shader_library.txt \\')
        print(f'      --candidates {args.out} --matches matches.tsv')
        return
    print(f'\ntested {tested:,} candidates -> {len(hits)} hits')
    if hits and args.write:
        with (HERE.parent / "Data" / "matches.tsv").open('a') as fh:
            for h, name in hits:
                fh.write(f'{h:016x}\t{name}\n')
        print('appended to matches.tsv')


if __name__ == '__main__':
    main()
