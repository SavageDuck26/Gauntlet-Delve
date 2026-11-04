#!/usr/bin/env python3
"""diff_locations.py - where the built quilt puts things, against where the scene says they are.

    python3 scripts/diff_locations.py scripts/arena_mod/quilt_test_mod.json

Reads the exported GLB (the file the level was built from), derives each node's UNIT the way the dev
build does (`dev_kind_map` + `dev_unit_slug` - the very functions the builder uses, so the grouping
cannot disagree), converts each node's translation to the engine frame with the builder's own
`to_engine_position`, and compares that with the placement records in the built `.level` (matched by
`murmur64(unit)`, which is what the writer stores as `template_hash`).

The build applies an affine pass after writing - the quilt snap and the auto-scale - so a raw difference
is not an error.  Each unit's CENTROID is compared and a per-axis scale+offset is fitted to those
centroids (that is exactly what the snap and the scale are).  What is left is the answer:

  * a unit whose placement COUNT differs from the scene's -> placements lost or duplicated;
  * a large residual after the fit                        -> that unit is genuinely out of place;
  * residual growing with distance from the origin        -> the scale is applied about the wrong pivot;
  * everything off by the same amount                      -> a frame error (axis swap or sign).

Rotations and node scales are compared per unit too, because a placement can sit in the right place and
face the wrong way.
"""
import argparse
import json
import math
import pathlib
import sys
from collections import defaultdict

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from level_from_glb import (decode_level, dev_kind_map, dev_unit_slug,  # noqa: E402
                            quat_rotate, read_glb, to_engine_position)
try:
    from level_from_glb import murmur64                     # re-exported there
except ImportError:                                          # pragma: no cover
    from mod_bundle_builder import murmur64


def fit(xs, ys):
    """Least-squares y = s*x + t."""
    n = len(xs)
    if n < 2:
        return 1.0, (ys[0] - xs[0]) if n else 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var < 1e-9:
        return 1.0, my - mx
    s = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var
    return s, my - s * mx


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('mod_json', type=pathlib.Path)
    ap.add_argument('--glb', type=pathlib.Path, default=None)
    ap.add_argument('--level', type=pathlib.Path, default=None)
    ap.add_argument('--unit-prefix', default='units/custom/duckomp_room/')
    ap.add_argument('--frame', default=None, choices=('y-up', 'engine'))
    ap.add_argument('--top', type=int, default=15)
    ap.add_argument('--grid', type=pathlib.Path, default=None,
                    help='build/grid.json - the snap and scale the build applied.  Without it the '
                         'transform is FITTED to the centroids, which outliers can bend badly.')
    a = ap.parse_args()

    spec = json.loads(a.mod_json.read_text())
    build = spec.get('build') or {}
    mod_dir = a.mod_json.resolve().parent
    glb = a.glb or pathlib.Path(build['glb'])
    if not pathlib.Path(glb).is_absolute():
        glb = (mod_dir / build['glb']).resolve()
    level = a.level or (mod_dir / 'custom_duckomp_room.level')
    frame = a.frame or build.get('mesh_frame') or 'y-up'
    deg_pos = 0 if frame == 'engine' else 90        # the y-up scene: engine = (x, z, -y)

    # ---- the scene side ------------------------------------------------------------
    # THE BUILDER'S OWN MAPPING FIRST (build/unit_map.json, written by the build): the mod json's
    # own_units list is hand-maintained and goes stale, and a wrong mapping invents drift that is not
    # there.  Slug and own_units are only fallbacks.
    own = {}
    umap = mod_dir / 'build' / 'unit_map.json'
    if umap.exists():
        own.update(json.loads(umap.read_text()))
        print('mapping: %d node(s) from %s' % (len(own), umap.name))
    for u in (build.get('own_units') or []):
        if u.get('base'):
            own.setdefault(u['base'], u['unit'])

    def unit_of(key: str) -> str:
        """The unit path the builder gives this dev key: the json's own_units, else the slug."""
        return own.get(key) or (a.unit_prefix + dev_unit_slug(key))

    js = read_glb(pathlib.Path(glb))
    dmap = dev_kind_map(js)
    nodes = js.get('nodes', [])
    scene = defaultdict(lambda: {'n': 0, 'p': [0.0, 0.0, 0.0], 'plist': [], 'rots': [], 'scales': []})
    for i, key in dmap.items():
        node = nodes[i]
        unit = unit_of(key)
        e = to_engine_position(list(node.get('translation') or [0.0, 0.0, 0.0]), deg_pos)
        rec = scene[unit]
        rec['n'] += 1
        for k in range(3):
            rec['p'][k] += e[k]
        rec['plist'].append(list(e))
        rec['rots'].append(tuple(round(v, 3) for v in (node.get('rotation') or [0.0, 0.0, 0.0, 1.0])))
        rec['scales'].append(tuple(round(v, 3) for v in (node.get('scale') or [1.0, 1.0, 1.0])))

    # ---- the built level -----------------------------------------------------------
    data = decode_level(pathlib.Path(level).read_bytes())
    built = defaultdict(lambda: {'n': 0, 'p': [0.0, 0.0, 0.0], 'plist': [], 'rots': [], 'scales': []})
    for e in data['entities']:
        rec = built[e['template_hash']]
        rec['n'] += 1
        for k in range(3):
            rec['p'][k] += e['position'][k]
        rec['plist'].append(list(e['position']))
        rec['rots'].append(tuple(round(v, 3) for v in (e.get('rotation') or [0.0, 0.0, 0.0, 1.0])))
        rec['scales'].append(tuple(round(v, 3) for v in (e.get('scale') or [1.0, 1.0, 1.0])))

    # THE COLLIDER OFFSET (FINDINGS 9H.41).  build_own_units.py moves a unit's MESH by a vector
    # inside the unit (the template's collider is anchored in the unit's frame and cannot move), and
    # the level writer moves every placement of that unit the other way - through the record's own
    # rotation and scale.  A diff that ignores this invents drift of exactly that size: the planks'
    # offset is 25.3 units, which is most of the way across the piece.
    offsets = {}
    op = mod_dir / 'build' / 'unit_offsets.json'
    if op.exists():
        offsets = (json.loads(op.read_text()) or {}).get('units') or {}
        print('offsets: %d unit(s) carry a collider offset (build/unit_offsets.json)' % len(offsets))

    rows = []
    for unit, s in scene.items():
        h = '0x%016x' % murmur64(unit)
        if h not in built:
            rows.append({'unit': unit, 'ns': s['n'], 'nl': 0, 'sc': s, 'lv': None,
                         'off': offsets.get(unit)})
            continue
        rows.append({'unit': unit, 'ns': s['n'], 'nl': built[h]['n'], 'sc': s, 'lv': built[h],
                     'off': offsets.get(unit)})
    if not rows:
        print('nothing matched - is --unit-prefix right?  (scene units look like %s...)'
              % list(scene)[:1])
        return 1
    grid = None
    gp = a.grid or (mod_dir / 'build' / 'grid.json')
    if pathlib.Path(gp).exists():
        grid = json.loads(pathlib.Path(gp).read_text())
        print('transform: %s -> snap %s, scale %s'
              % (pathlib.Path(gp).name, grid.get('snap'), grid.get('scale')))
    return report(rows, a.top, grid)


def report(rows, top, grid=None):
    """Compare the level against the scene, through the transform the build actually applied."""
    sc = [r for r in rows if r['lv'] is not None and r['sc']['n'] and r['lv']['n']]
    if not sc:
        print('no unit is present on both sides')
        return 1
    for r in sc:
        r['sp'] = [r['sc']['p'][k] / r['sc']['n'] for k in range(3)]
        r['lp'] = [r['lv']['p'][k] / r['lv']['n'] for k in range(3)]
    if grid and grid.get('scale'):
        sx, sy = (float(v) for v in grid['scale'])
        _snap = grid.get('snap') or [0.0, 0.0, 0.0]
        dx, dy = float(_snap[0]), float(_snap[1])
        print("expect : level = (scene %+.3f, %+.3f) * (%.6f, %.6f)   <- the build's own snap and "
              "scale" % (dx, dy, sx, sy))
    else:
        sx, tx = fit([r['sp'][0] for r in sc], [r['lp'][0] for r in sc])
        sy, ty = fit([r['sp'][1] for r in sc], [r['lp'][1] for r in sc])
        dx, dy = tx, ty
        print('expect : FITTED level = scene * (%.6f, %.6f) + (%.3f, %.3f)  (no grid.json - outliers '
              'bend this)' % (sx, sy, tx, ty))
    print('         whatever is left after this IS the error\n')

    # PER PLACEMENT, through the record's own rotation and scale, because that is how the writer
    # applies the collider offset: record = node - quat_rotate(record.rotation, offset * scale).
    # Each node is paired with the record that predicts it best, so a unit with several placements
    # cannot hide a swap behind a centroid that happens to average out.
    for r in sc:
        nodes = r['sc']['plist']
        recs = r['lv']['plist']
        rots = r['lv']['rots']
        scs = r['lv']['scales']
        off = r.get('off')
        worst = 0.0
        for node in nodes:
            best = None
            for pos, q, s in zip(recs, rots, scs):
                e = list(node)
                if off and max(abs(v) for v in off) > 1e-6:
                    w = quat_rotate(q, [off[0] * s[0], off[1] * s[1], off[2] * s[2]])
                    e = [e[k] - w[k] for k in range(3)]
                e = [(e[0] + dx) * sx, (e[1] + dy) * sy, e[2]]
                d = math.hypot(e[0] - pos[0], e[1] - pos[1])
                if best is None or d < best:
                    best = d
            worst = max(worst, best if best is not None else 0.0)
        r['d'] = (worst, 0.0)
        r['mag'] = worst
        r['matched'] = sum(1 for n in nodes if n)     # how many scene nodes have a partner
    order = sorted(sc, key=lambda r: -r['mag'])
    print('%-30s %5s %5s  %-19s %-19s %8s' %
          ('unit', 'scene', 'level', 'scene centroid', 'level centroid', 'worst err'))
    for r in order[:top]:
        flag = '  COUNT' if r['ns'] != r['nl'] else ('  OFF' if r['mag'] > 1.0 else '')
        print('%-30s %5d %5d  (%7.2f,%7.2f)   (%7.2f,%7.2f)  %7.2f%s'
              % (r['unit'].rsplit('/', 1)[-1][:30], r['ns'], r['nl'],
                 r['sp'][0], r['sp'][1], r['lp'][0], r['lp'][1], r['mag'], flag))

    missing = [r for r in rows if r['lv'] is None]
    count = [r for r in sc if r['ns'] != r['nl']]
    off = [r for r in sc if r['mag'] > 1.0]
    zoff = sorted(r['lp'][2] - r['sp'][2] for r in sc)
    print('\nunits in the scene %d, placed %d, missing entirely %d'
          % (len(rows), len(sc), len(missing)))
    full = [r for r in sc if r['ns'] == r['nl']]
    print('count mismatches %d (the cull drops what is outside the piece box), residual > 1 unit %d, '
          'worst %.2f units' % (len(count), len(off), order[0]['mag'] if order else 0.0))
    if full:
        print('units placed in full: worst error %.2f units, median %.2f'
              % (max(r['mag'] for r in full),
                 sorted(r['mag'] for r in full)[len(full) // 2]))
    if sc:
        print('height: level_z - scene_z ranges %.2f .. %.2f (the piece is snapped in x/y only, '
              'so a constant here is the floor alignment, not an error)'
              % (zoff[0], zoff[-1]))
    for r in count[:top]:
        print('   COUNT %-38s scene %d, level %d' % (r['unit'], r['ns'], r['nl']))
    for r in missing[:top]:
        print('   MISSING %-36s scene %d, level 0' % (r['unit'], r['ns']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
