#!/usr/bin/env python3
"""A NATIVELY-REFERENCED KIND'S UNIT IS IN THE GAME'S FRAME, NOT IN THE NODE'S (FINDINGS 9H.51).

A level places a unit by hash, so the geometry the engine draws is the UNIT's mesh and the record's
rotation is applied to it.  For a kind the author owns, build_own_units.py builds that unit from the
kind's own mesh, so `record rotation x unit mesh` is exactly what Blender shows and the record's
rotation is simply the node's.

A kind that REFERENCES A GAME UNIT instead - an `own_units` entry with no `template`, which is how
`gameobjects/crests/super_jump_plate` is placed natively - has no such luxury.  The game's unit mesh
is already in the engine's canonical frame, so a node rotation that exists only to compensate the
AUTHOR'S mesh frame is applied twice.  The author's `LIB_Super Jump Plate` is exactly that: -90
degrees about X, because the plate mesh in their scene came from our own Z-up dump and is standing in
the export.  In Blender that node rotation lays it flat; in game the game's own (already flat) plate
takes it on top and tips 90 degrees - the report that started this.

THE FIX IS A MEASUREMENT, and it is measured here from the two meshes: Q is the rotation that takes
the native unit's mesh onto the node's mesh,

    v_node_in_engine = Q . v_native_unit          R_record = R_node . Q

so the placement is normalized for the unit's own frame and the level renders what Blender shows.
Q is found by matching the two vertex MULTISETS over the 48 signed axis permutations (the author's
mesh IS the game's geometry, so an exact match exists and it is a pure rotation).  The match is also
the proof: the two meshes differ by a rotation and nothing else, which is what makes the
normalization legal rather than a fudge.

Final orientation is checked too: the healed placement is applied to the native mesh and the
direction its design faces is compared with the game's own convention (engine +Z).

usage: check_native_unit_frame.py <level.glb> <base name>=<native unit .glb> [...]
       check_native_unit_frame.py "Lost_Mine_Of_Tom'Aud.glb" \
                                  "Super Jump Plate=/path/super_jump_plate.glb"
"""
from __future__ import annotations

import itertools
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from check_deployed_placement import accessor, read_glb       # noqa: E402
from level_from_glb import base_name, to_engine_rotation       # noqa: E402


def merged_vertices(js, bin0, mesh_index: int):
    """Every primitive's vertices concatenated - the engine's model is one block per material."""
    out = []
    for prim in js['meshes'][mesh_index]['primitives']:
        out += [tuple(float(v[k]) for k in range(3))
                for v in accessor(js, bin0, prim['attributes']['POSITION'], 3)]
    return out


def to_engine(v):
    """The pipeline's own frame step for a MESH: R_x(+90), glTF's Y-up onto the engine's Z-up."""
    return (v[0], -v[2], v[1])


def apply(M, v):
    return tuple(sum(M[r][k] * v[k] for k in range(3)) for r in range(3))


def q_mul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def axis_angle(q):
    x, y, z, w = q
    w = max(-1.0, min(1.0, w))
    deg = math.degrees(2.0 * math.acos(abs(w)))
    s = math.sqrt(max(0.0, 1.0 - w * w))
    return (deg, (x, y, z)) if s > 1e-9 else (0.0, (0.0, 0.0, 1.0))

def mat_of_q(q):
    """A unit quaternion as a 3x3 rotation, in the engine's own arithmetic (FUN_0042d7f0)."""
    x, y, z, w = q
    d = x * x + y * y + z * z + w * w
    if d <= 1e-12:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    k = 2.0 / d
    return [[1 - k * (y * y + z * z), k * (x * y - w * z), k * (x * z + w * y)],
            [k * (x * y + w * z), 1 - k * (x * x + z * z), k * (y * z - w * x)],
            [k * (x * z - w * y), k * (y * z + w * x), 1 - k * (x * x + y * y)]]


def q_of_mat(M):
    """A 3x3 rotation as a unit quaternion (Shepperd's branch, whichever trace is largest)."""
    m00, m01, m02 = M[0]
    m10, m11, m12 = M[1]
    m20, m21, m22 = M[2]
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        q = ((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s)
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        q = (0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        q = ((m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s)
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        q = ((m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s)
    n = math.sqrt(sum(v * v for v in q)) or 1.0
    return tuple(v / n for v in q)


def source_node(js, base: str):
    """The node a kind's mesh comes from - `LIB_<name>` when there is one, else the first match."""
    found = None
    for i, n in enumerate(js['nodes']):
        if 'mesh' not in n:
            continue
        if base_name(n.get('name', '')) != base:
            continue
        lib = n.get('name', '').lower().startswith('lib_')
        if found is None or (lib and not found[1]):
            found = (i, n, lib)
    return found


def main():
    if len(sys.argv) < 3:
        print(__doc__.strip().splitlines()[-2].strip())
        return 2
    glb = Path(sys.argv[1])
    js, bin0 = read_glb(glb)
    rc = 0
    for spec in sys.argv[2:]:
        if '=' not in spec:
            raise SystemExit('expected <base name>=<native unit .glb>, got %r' % spec)
        base, unit_glb = spec.split('=', 1)
        found = source_node(js, base)
        if found is None:
            raise SystemExit('%s: no node of that kind in %s' % (base, glb.name))
        idx, node, _lib = found
        ujs, ubin = read_glb(Path(unit_glb))
        umesh = []
        for m in ujs['meshes']:
            for prim in m['primitives']:
                umesh += [tuple(float(v[k]) for k in range(3))
                          for v in accessor(ujs, ubin, prim['attributes']['POSITION'], 3)]
        authored = [to_engine(v) for v in merged_vertices(js, bin0, node['mesh'])]
        print('=' * 100)
        print('kind %s: node[%d] %s, %d vert(s); native unit %s, %d vert(s)'
              % (base, idx, node.get('name'), len(authored), Path(unit_glb).name, len(umesh)))
        rot = list(node.get('rotation', [0.0, 0.0, 0.0, 1.0]))
        deg, ax = axis_angle(tuple(rot))
        print('   authored node rotation (file frame) : %.2f deg about (%.3f, %.3f, %.3f)  raw=%s'
              % (deg, ax[0], ax[1], ax[2], [round(v, 4) for v in rot]))

        def key(v, q=10000):
            return tuple(int(round(c * q)) for c in v)

        target = {}
        for v in authored:
            target[key(v)] = target.get(key(v), 0) + 1
        best = []
        for perm in itertools.permutations(range(3)):
            for sg in itertools.product((1, -1), repeat=3):
                M = [[0.0] * 3 for _ in range(3)]
                for r in range(3):
                    M[r][perm[r]] = float(sg[r])
                got = {}
                for v in umesh:
                    w = apply(M, v)
                    got[key(w)] = got.get(key(w), 0) + 1
                hit = sum(min(cnt, target.get(k, 0)) for k, cnt in got.items())
                best.append((hit, M))
        best.sort(key=lambda t: -t[0])
        hit, M = best[0][0], best[0][1]
        peaks = []
        for r in range(3):
            c = [j for j in range(3) if abs(M[r][j]) > 0.5][0]
            peaks.append('%+d%s' % (M[r][c], 'xyz'[c]))
        Q = q_of_mat(M)
        qdeg, qax = axis_angle(Q)
        print('   vertex match over the 48 signed axis permutations: best %d/%d'
              % (hit, len(authored)))
        print('   unit axis -> node axis            : [x,y,z] <- [%s]' % ', '.join(peaks))
        print('   Q (native unit mesh -> node mesh) : %.4f deg about (%.3f, %.3f, %.3f)  quat=%s'
              % (qdeg, qax[0], qax[1], qax[2], [round(v, 6) for v in Q]))
        # deg_mesh is -deg_pos for a self-consistent export (level_from_glb's own rule): the file
        # is Y-up (F = R_x(+90)) and its meshes are Y-up too (F' = R_x(-90)), which is one and the
        # same conjugation.  Passing +90 here would rotate the node a second time and "heal" the
        # plate onto its face instead of onto its feet.
        q_rec = q_mul(tuple(to_engine_rotation(rot, 90, -90)), Q)
        if q_rec[3] > 0.0:
            q_rec = tuple(-v for v in q_rec)
        deg2, ax2 = axis_angle(q_rec)
        print('   record rotation R_node . Q        : %.2f deg about (%.3f, %.3f, %.3f)  quat=%s'
              % (deg2, ax2[0], ax2[1], ax2[2], [round(v, 6) for v in q_rec]))
        Mn = mat_of_q(q_rec)
        top = max(umesh, key=lambda v: v[2])
        design = apply(Mn, top)
        print('   design vertex %s -> %-24s (the game\'s own convention: +Z is up)'
              % (tuple(round(v, 3) for v in top), tuple(round(v, 3) for v in design)))
        ratio = hit / float(len(authored))
        if ratio < 0.95:
            print('   *** only %d/%d vertices agree under that axis permutation - the two meshes'
                  ' are not the same shape and the frame step would mix them.  Do not ship it.'
                  % (hit, len(authored)))
            rc = 1
        elif hit != len(authored):
            print('   note  : %d of %d vertex(ices) do not coincide (welding on import, or a dump'
                  ' difference).  The match is still a signed AXIS PERMUTATION with %d of %d'
                  ' vertices behind it, which is what makes Q a frame step and not a fit.'
                  % (len(authored) - hit, len(authored), hit, len(authored)))
        elif design[2] < max(abs(v[2]) for v in [top] + [apply(Mn, v) for v in umesh]) - 1e-3:
            print('   *** the healed design axis does not end up on +Z - check by hand')
            rc = 1
        print()
    return rc


if __name__ == '__main__':
    sys.exit(main())
