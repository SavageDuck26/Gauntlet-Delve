#!/usr/bin/env python3
"""measure_piece.py - the TRUE engine size of a quilt piece, from its GEOMETRY.

    python3 scripts/measure_piece.py scripts/arena_mod/quilt_test_mod.json

The build already reports a "content" extent, but that is measured from PLACEMENT ORIGINS - where each
node's pivot sits - not from the meshes.  A scene whose objects have their origins off the geometry (or
whose size comes from modifiers) can be several units out either way, and a piece that is "1x6" by
pivots can be 1x3.5 by geometry.  This measures what the engine will actually draw:

  * every MESH object, MODIFIERS APPLIED (so a MIRROR modifier's second half counts);
  * `LIB_` masters and anything named 'throwaway' EXCLUDED - they are reference objects, not the piece;
  * world-space vertex bounds, converted to the engine frame, against the 16-unit quilt cell.

Axes come out as the engine's: x is east-west (the piece's LENGTH), y is north-south (its WIDTH), z is up.
"""
import json
import pathlib
import subprocess
import sys

BLENDER_SIDE = r'''
import bpy, json, sys
dg = bpy.context.evaluated_depsgraph_get()

def excluded(name):
    n = name.strip()
    return n.upper().startswith('LIB_') or 'throwaway' in n.lower()

objs = []
for o in bpy.data.objects:
    if o.type != 'MESH' or o.data is None or excluded(o.name):
        continue
    ev = o.evaluated_get(dg)
    me = ev.to_mesh()
    if me is None:
        continue
    vs = [o.matrix_world @ v.co for v in me.vertices] if len(me.vertices) else []
    ev.to_mesh_clear()
    if not vs:
        continue
    lo = [min(v[i] for v in vs) for i in range(3)]
    hi = [max(v[i] for v in vs) for i in range(3)]
    objs.append({'name': o.name, 'lo': lo, 'hi': hi, 'verts': len(vs)})

out = sys.argv[sys.argv.index('--') + 1] if '--' in sys.argv else '/tmp/piece_bounds.json'
open(out, 'w').write(json.dumps(objs))
print('MEASURED %d object(s) -> %s' % (len(objs), out))
'''


def main() -> int:
    ap_json = sys.argv[1] if len(sys.argv) > 1 else 'scripts/arena_mod/quilt_test_mod.json'
    spec = json.loads(pathlib.Path(ap_json).read_text())
    build = spec.get('build') or {}
    blend = pathlib.Path(build['blend'])
    if not blend.is_absolute():
        blend = pathlib.Path(ap_json).resolve().parent / blend
    blender = build.get('blender') or 'blender'
    quilt = build.get('quilt') or {}
    cell = float(quilt.get('cell_units', 16))
    want_len, want_wid = float(quilt.get('cells_ew', 6)), float(quilt.get('cells_ns', 1))

    side = pathlib.Path('/tmp/_measure_piece_side.py')
    side.write_text(BLENDER_SIDE)
    out = pathlib.Path('/tmp/piece_bounds.json')
    if out.exists():
        out.unlink()
    r = subprocess.run([blender, '--background', str(blend), '--python', str(side), '--', str(out)],
                       capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if line.startswith('MEASURED'):
            print(line)
    if not out.exists():
        print('Blender did not write the measurement; is %s runnable?' % blender)
        print((r.stderr or r.stdout)[-1500:])
        return 1
    objs = json.loads(out.read_text())
    if not objs:
        print('no measurable geometry')
        return 1

    def bounds(items):
        lo = [min(o['lo'][i] for o in items) for i in range(3)]
        hi = [max(o['hi'][i] for o in items) for i in range(3)]
        return lo, hi

    lo, hi = bounds(objs)
    ext = [hi[i] - lo[i] for i in range(3)]
    print('\nTHE PIECE, IN ENGINE UNITS (LIB_ and throwaway excluded, modifiers applied)')
    print('  bounds   x %8.2f .. %8.2f   y %8.2f .. %8.2f   z %8.2f .. %8.2f'
          % (lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]))
    print('  extent   length(x) %7.2f   width(y) %7.2f   height(z) %7.2f' % (ext[0], ext[1], ext[2]))
    print('  CELLS    length %.2f (declared %g)   width %.2f (declared %g)   cell = %g units'
          % (ext[0] / cell, want_len, ext[1] / cell, want_wid, cell))
    verdict = []
    if ext[0] / cell < want_len - 0.2:
        verdict.append('SHORT by %.2f cells (%.1f units) - it cannot reach its far through cell'
                       % (want_len - ext[0] / cell, want_len * cell - ext[0]))
    if ext[1] / cell > want_wid + 0.2:
        verdict.append('WIDE by %.2f cells' % (ext[1] / cell - want_wid))
    print('  verdict  %s' % ('; '.join(verdict) if verdict else 'fits the cells its name declares'))

    print('\n  what sets the bounds:')
    for label, rank in (('length (x)', 0), ('width (y)', 1), ('height (z)', 2)):
        top = sorted(objs, key=lambda o: -(o['hi'][rank] - o['lo'][rank]))[:3]
        print('    %-11s %s' % (label, ', '.join(
            '%s %.2f' % (o['name'][:22], o['hi'][rank] - o['lo'][rank]) for o in top)))

    for tag, prefix in (('floors', 'Floor'), ('walls', 'Cube'), ('planks', 'Plank')):
        sel = [o for o in objs if o['name'].startswith(prefix)]
        if not sel:
            continue
        l2, h2 = bounds(sel)
        print('    %-11s %2d obj  x %.2f..%.2f (%.2f = %.2f cells)'
              % (tag, len(sel), l2[0], h2[0], h2[0] - l2[0], (h2[0] - l2[0]) / cell))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
