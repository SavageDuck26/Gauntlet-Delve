#!/usr/bin/env python3
"""Author collision from the GLB's own names: `_walkable` quads and `_cbb` boxes.

WHY THIS EXISTS
---------------
The unit-template routes answer "which native collider does this object wear?", not
"where is this object and what shape is it?".  That is why a `_cbb` box needed a
per-kind record-scale multiplier and an inverse mesh pre-scale (9H.114/9H.115), and
why a `_walkable` tile was always the template's 8x8 patch at the template's own
box corner (9H.41).  This module produces the two primitives the author actually
asks for, in the LEVEL's final frame:

  * `_walkable` - split the object's mesh into 4-vertex planes (one thin box per
    planar quad, including the sloped quads of a NAV staircase);
  * `_cbb`      - one oriented bounding box per placed object, at the object's own
    bbox and orientation.

The output is a manifest of abstract boxes (centre, rotation, half-extents, plus a
world-axis AABB for a runtime spawner that cannot take a rotation).  It does not
depend on the template hull, the blob, or the placement scale: the numbers are the
object's own geometry.

NAV MASTERS ARE PLACEMENTS, NOT PALETTE SOURCES (9H.139).  `placed_nodes()` skips a
`gauntlet_master` node so a LIB_ palette source is not emitted twice.  A NAV marker is
a collision input, not a palette source, so its master must emit its own box as well
as its `_mirror_*` copies; the skip therefore exempts `gauntlet_nav`.  Without that
exemption the original rail/plank marker silently vanished and only the mirrors
collided.  The level builder still skips NAV nodes as VISUAL units, so the extra
record is collision only.

WHAT IS PROVEN, AND WHAT IS NOT
-------------------------------
Proven here, and checked by `--selftest`:
  * a triangulated quad (two coplanar triangles sharing one edge) can be recovered
    as one 4-vertex plane, exactly;
  * the node's own transform is `T * R * (S * grid) * mesh`, the same order the
    engine applies to a unit, so the grid is applied in the node's LOCAL frame
    (`snap_level_to_grid` scales the record's local scale, not the world);
  * a `_cbb` object's local mesh bbox gives an oriented box at its own place.

NOT proven here: whether the runtime `PhysicsWorld.spawn_box` takes (position,
half-extents) or (half-extents, position), and whether its optional names produce
a static floor/wall filter.  Those are settled by the `CollisionProbe` in-game
test, not by this file.  The manifest therefore carries BOTH the oriented box and
its world-axis AABB, so the runtime side can use whichever the engine proves.

THE CONTRACT
------------
A `_walkable` mesh must decompose into quads.  A leftover triangle is an ERROR in
strict mode (the default), with its node and coordinates, because a rectangular
proxy over a lone triangle would over-cover the floor.  `--allow-triangles` turns
that into an approximate AABB and says so in the manifest.  A non-rectangular quad
is treated the same way: exact rectangles are the proven shape, anything else is
marked `approx`.

Usage is in `build_collision_map.py`; this module is import-only.
"""
from __future__ import annotations

import json
import math
import re
import struct
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# The render/level tools already own the frame and naming rules.  Import them instead of
# copying them: two copies disagreeing is exactly how a unit gets built under one name and
# resolved under another (FINDINGS 9H.40), and this file must agree with both.
from level_from_glb import (accessor_vec3, ignored_node, quat_rotate,
                            to_engine_position, to_engine_rotation, placed_scale)
from build_own_units import rotate_x

Vec3 = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]

# A quad whose corners miss a rectangle by more than this (engine units) is approximate.
RECT_TOL = 1e-3
# The skin the engine adds around a fitted collider box (measured in game, FINDINGS 9H.46).
SKIN = 0.025
# Two triangles are coplanar when their normals are within this many degrees and their
# plane offsets agree within PLANE_TOL.
COPLANAR_DEG = 1.0
PLANE_TOL = 1e-3
# Welding tolerance in the mesh's local frame.  A glTF export splits vertices at UV/normal
# seams, so the SAME position arrives as several indices; without welding no edge is shared
# and no two triangles can pair.
WELD_EPS = 1e-4


def vadd(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def vsub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def vmul(a: Vec3, k: float) -> Vec3:
    return (a[0] * k, a[1] * k, a[2] * k)


def vdot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def vcross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def vlen(a: Vec3) -> float:
    return math.sqrt(vdot(a, a))


def vnorm(a: Vec3, what: str = 'vector') -> Vec3:
    n = vlen(a)
    if n < 1e-12:
        raise ValueError('%s is degenerate (length %.3g)' % (what, n))
    return (a[0] / n, a[1] / n, a[2] / n)


def vmid(a: Vec3, b: Vec3) -> Vec3:
    return ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5, (a[2] + b[2]) * 0.5)


def quat_mul(a: Quat, b: Quat) -> Quat:
    """Hamilton product, xyzw.  `quat_mul(a, b)` rotates by b first, then a."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def quat_from_basis(u: Vec3, v: Vec3, n: Vec3) -> Quat:
    """The xyzw quaternion of the rotation whose columns are u, v, n (right-handed)."""
    m00, m01, m02 = u[0], v[0], n[0]
    m10, m11, m12 = u[1], v[1], n[1]
    m20, m21, m22 = u[2], v[2], n[2]
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w, x, y, z = 0.25 * s, (m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w, x, y, z = (m21 - m12) / s, 0.25 * s, (m01 + m10) / s, (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w, x, y, z = (m02 - m20) / s, (m01 + m10) / s, 0.25 * s, (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w, x, y, z = (m10 - m01) / s, (m02 + m20) / s, (m12 + m21) / s, 0.25 * s
    q = (x, y, z, w)
    nq = math.sqrt(sum(c * c for c in q))
    if nq < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    q = tuple(c / nq for c in q)
    # q and -q are the same rotation; use the branch the level records use (w >= 0).
    return q if q[3] >= 0.0 else (-q[0], -q[1], -q[2], -q[3])


def quat_matrix(q: Quat):
    """The 3x3 rotation matrix of an xyzw quaternion, row-major."""
    x, y, z, w = q
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return ((1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy)),
            (2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx)),
            (2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy)))


def aabb_of_obb(center: Vec3, q: Quat, half: Vec3) -> Tuple[Vec3, Vec3]:
    """World-axis AABB of an oriented box: |R| * half-extents."""
    m = quat_matrix(q)
    h = (abs(m[0][0]) * half[0] + abs(m[0][1]) * half[1] + abs(m[0][2]) * half[2],
         abs(m[1][0]) * half[0] + abs(m[1][1]) * half[1] + abs(m[1][2]) * half[2],
         abs(m[2][0]) * half[0] + abs(m[2][1]) * half[1] + abs(m[2][2]) * half[2])
    return center, h


def canonical_quat(q: Quat) -> Quat:
    """q and -q are the same rotation; keep w >= 0 so the manifest is stable/diffable."""
    return q if q[3] >= 0.0 else (-q[0], -q[1], -q[2], -q[3])


def axis_aligned(q: Quat) -> bool:
    """True when the rotation is a signed permutation (0/90/180/270 about world axes).

    A world-axis AABB is EXACT for such a box (the box's own axes are world axes), even
    though its half-extents may be permuted.  This is what makes a 90-degree yawed plank's
    runtime AABB exact while a 45-degree or sloped one is only an approximation.
    """
    m = quat_matrix(q)
    for row in m:
        nz = [abs(v) for v in row if abs(v) > 1e-6]
        if len(nz) != 1 or abs(nz[0] - 1.0) > 1e-5:
            return False
    return True


def strip_walkable(name: str) -> str:
    """`LIB_Road_walkable` -> `LIB_Road`: the marker is a flag, not an identity.

    The marker may be followed by Blender's numeric duplicate suffix, the exporter's `#NNN`
    or a `_mirror` convention (`NAV_Planks_walkable.001`); see has_marker().
    """
    return re.sub(r'(?i)_walkable(?=_|$|\.|#)', '', name or '')


def node_family(name: str) -> str:
    """The family key of any node, with both author markers removed.

    `LIB_Plank.001_walkable_mirror` and `Plank.001` are one family.  `_cbb` goes through
    `build_own_units.collision_family` (the key the build already uses); `_walkable` is the
    same rule with its marker stripped first.  The exporter's `_inst` suffix is removed here
    (and only here): it is an instance marker, not part of the author's kind, and without
    this every plank instance would report its own family (`Plank.001_inst`, ...).
    """
    from build_own_units import base_name, collision_family
    fam = collision_family(strip_walkable(name))
    fam = re.sub(r'(?i)_inst(?:[._]\d+)?$', '', fam)
    return base_name(fam)


def has_marker(name: str, marker: str) -> bool:
    # A MARKER IS A FLAG, NOT A SUFFIX: Blender's duplicate naming appends `.001` AFTER it
    # (`NAV_Planks_walkable.001`), and the exporter's own `#319` / mirror suffixes do the same.
    # Requiring the marker to sit at the very end silently dropped two of the author's three
    # walkable planes on quilt_test_encounter (measured: 1 of 3 emitted).  The `_cbb` path
    # survived because node_family() strips the numeric suffix BEFORE comparing families.
    return bool(re.search(r'(?i)%s(?=_|$|\.|#)' % re.escape(marker), name or ''))



_COMPONENT = {5120: ('b', 1), 5121: ('B', 1), 5122: ('h', 2),
              5123: ('H', 2), 5125: ('I', 4), 5126: ('f', 4)}


def accessor_scalar(js: dict, index: int) -> List[int]:
    """A SCALAR accessor as integers (indices), straight out of the GLB's BIN chunk."""
    acc = js['accessors'][index]
    if acc.get('type') != 'SCALAR':
        raise ValueError('accessor %d is %s, expected SCALAR' % (index, acc.get('type')))
    bv = js['bufferViews'][acc['bufferView']]
    blob = js.get('_bin') or b''
    base = bv.get('byteOffset', 0) + acc.get('byteOffset', 0)
    code, size = _COMPONENT[acc['componentType']]
    stride = bv.get('byteStride') or size
    out = []
    for i in range(acc['count']):
        off = base + i * stride
        if off + size > len(blob):
            raise ValueError('accessor %d runs past the BIN chunk' % index)
        out.append(struct.unpack_from('<' + code, blob, off)[0])
    return out


def mesh_triangles(js: dict, mesh_index: int, mesh_deg: int) -> List[Tuple[Vec3, Vec3, Vec3]]:
    """Every triangle of a mesh, in the ENGINE's mesh frame, vertices welded.

    glTF splits vertices at every UV/normal seam, so the raw index buffer contains many
    copies of one position and no two triangles share an index.  Welding by position is what
    makes edge adjacency (and therefore quad recovery) possible.
    """
    tris: List[Tuple[Vec3, Vec3, Vec3]] = []
    mesh = js['meshes'][mesh_index]
    for prim in mesh.get('primitives', []):
        if prim.get('mode', 4) != 4:          # TRIANGLES only; strips/fans are not exported
            continue
        if 'POSITION' not in prim.get('attributes', {}):
            continue
        raw = accessor_vec3(js, prim['attributes']['POSITION'])
        if not raw:
            continue
        if 'indices' in prim:
            idx = accessor_scalar(js, prim['indices'])
        else:
            idx = list(range(len(raw)))
        # Weld on the ROTATED position: rotate_x is rigid, so welding before or after is
        # equivalent, and doing it after means the rest of the file never sees the file's
        # frame again.
        welded: List[Vec3] = []
        lookup: Dict[Tuple[int, int, int], int] = {}
        remap: List[int] = []
        for p in raw:
            p = rotate_x([p], mesh_deg)[0]
            key = (int(round(p[0] / WELD_EPS)), int(round(p[1] / WELD_EPS)),
                   int(round(p[2] / WELD_EPS)))
            j = lookup.get(key)
            if j is None:
                j = len(welded)
                lookup[key] = j
                welded.append(p)
            remap.append(j)
        for i in range(0, len(idx) - 2, 3):
            a, b, c = remap[idx[i]], remap[idx[i + 1]], remap[idx[i + 2]]
            if a == b or b == c or a == c:
                continue
            pa, pb, pc = welded[a], welded[b], welded[c]
            if vlen(vcross(vsub(pb, pa), vsub(pc, pa))) * 0.5 < 1e-10:
                continue
            tris.append((pa, pb, pc))
    return tris


def mesh_local_bbox(js: dict, mesh_index: int, mesh_deg: int) -> Tuple[Vec3, Vec3]:
    """The mesh's local bbox in the engine's mesh frame (all primitives)."""
    lo = [1e30, 1e30, 1e30]
    hi = [-1e30, -1e30, -1e30]
    for prim in js['meshes'][mesh_index].get('primitives', []):
        if 'POSITION' not in prim['attributes']:
            continue
        for p in accessor_vec3(js, prim['attributes']['POSITION']):
            p = rotate_x([p], mesh_deg)[0]
            for k in range(3):
                lo[k] = min(lo[k], p[k])
                hi[k] = max(hi[k], p[k])
    if lo[0] > hi[0]:
        raise ValueError('mesh %d has no positions' % mesh_index)
    return (lo[0], lo[1], lo[2]), (hi[0], hi[1], hi[2])



@dataclass
class Quad:
    corners: List[Vec3]                  # 4 corners, CCW seen from the normal
    normal: Vec3
    approx: bool = False
    why: str = ''


def _tri_normal(t: Tuple[Vec3, Vec3, Vec3]) -> Vec3:
    return vnorm(vcross(vsub(t[1], t[0]), vsub(t[2], t[0])), 'triangle')


def _edge_key(a: Vec3, b: Vec3) -> Tuple[Tuple[int, int, int], Tuple[int, int, int]]:
    ka = (int(round(a[0] / WELD_EPS)), int(round(a[1] / WELD_EPS)), int(round(a[2] / WELD_EPS)))
    kb = (int(round(b[0] / WELD_EPS)), int(round(b[1] / WELD_EPS)), int(round(b[2] / WELD_EPS)))
    return (ka, kb) if ka <= kb else (kb, ka)


def _same(a: Vec3, b: Vec3) -> bool:
    return vlen(vsub(a, b)) <= WELD_EPS


def _quad_from_pair(t1: Tuple[Vec3, Vec3, Vec3], t2: Tuple[Vec3, Vec3, Vec3]):
    """The 4 corners of two triangles sharing exactly one edge, or None.

    Layout: t1 = (tip1, e0, e1), t2 = (tip2, e0, e1) after rotation into that form.
    The union boundary is tip1 -> e0 -> tip2 -> e1.
    """
    def edges(t):
        return {_edge_key(t[0], t[1]): (t[0], t[1]),
                _edge_key(t[1], t[2]): (t[1], t[2]),
                _edge_key(t[2], t[0]): (t[2], t[0])}
    e1, e2 = edges(t1), edges(t2)
    shared = set(e1) & set(e2)
    if len(shared) != 1:
        return None
    key = next(iter(shared))
    e0, e1v = e1[key]

    def tip(t):
        on = [p for p in t if _edge_key(p, e0) == key or _edge_key(p, e1v) == key]
        if len(on) != 2:
            return None
        for p in t:
            if not any(_same(p, q) for q in on):
                return p
        return None

    tip1, tip2 = tip(t1), tip(t2)
    if tip1 is None or tip2 is None or _same(tip1, tip2):
        return None
    # BUILD THE BOUNDARY IN THE TRIANGLES' WINDING, not in the shared edge's stored
    # direction.  t1's boundary is e1 -> tip1 -> e0 (the shared edge runs e0 -> e1 in t1),
    # and t2 continues e0 -> tip2 -> e1, so the union is e1, tip1, e0, tip2.  Returning
    # [tip1, e0, tip2, e1] instead reverses the winding and gives the box a 180-degree yaw
    # (harmless for a symmetric box, but it hides a real winding bug in any future triangle
    # work, and the selftest is here to catch exactly that).
    return [e1v, tip1, e0, tip2]


def extract_quads(tris: Sequence[Tuple[Vec3, Vec3, Vec3]]):
    """Pair coplanar adjacent triangles into 4-vertex planes.

    A quad exported by Blender arrives as exactly two triangles sharing their diagonal.  The
    pairing is exact: both triangles must be coplanar (normal within COPLANAR_DEG and plane
    offset within PLANE_TOL) and the union must be a simple 4-gon.  Pairing is greedy by
    coplanarity, so a triangle is never used twice.

    Returns (quads, leftover_triangles); the caller decides whether a leftover is fatal.
    """
    normals = [_tri_normal(t) for t in tris]
    edge_to_tris: Dict[Tuple, List[int]] = defaultdict(list)
    for i, t in enumerate(tris):
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            edge_to_tris[_edge_key(a, b)].append(i)

    candidates = []
    cos_tol = math.cos(math.radians(COPLANAR_DEG))
    for key, owners in edge_to_tris.items():
        if len(owners) != 2:
            continue
        i, j = owners
        if vdot(normals[i], normals[j]) < cos_tol:
            continue
        pi, pj = vdot(normals[i], tris[i][0]), vdot(normals[j], tris[j][0])
        if abs(pi - pj) > PLANE_TOL:
            continue
        corners = _quad_from_pair(tris[i], tris[j])
        if corners is None:
            continue
        # Score: coplanarity first, then how rectangular the union is.  The rectangle test
        # is what makes one diagonal pair win over the other in a symmetric grid.
        try:
            u = vnorm(vsub(corners[1], corners[0]), 'quad edge')
            v = vnorm(vsub(corners[3], corners[0]), 'quad edge')
        except ValueError:
            continue
        score = (1.0 - abs(vdot(normals[i], normals[j]))) + abs(vdot(u, v))
        candidates.append((score, i, j, corners, normals[i]))
    candidates.sort(key=lambda c: c[0])

    used = [False] * len(tris)
    quads: List[Quad] = []
    for _score, i, j, corners, n in candidates:
        if used[i] or used[j]:
            continue
        used[i] = used[j] = True
        quads.append(Quad(corners=corners, normal=n))
    leftovers = [tris[i] for i in range(len(tris)) if not used[i]]
    return quads, leftovers


def quad_axes(quad: Quad):
    """(center, u, v, n, (half_u, half_v), rectangularity_error) for a quad.

    The proxy is a rectangle in the quad's own plane.  A quad that is not a rectangle cannot
    be covered exactly by one, so the caller marks it approximate (or refuses it).

    The normal is used AS GIVEN.  The caller decides which way a walkable face points (in
    WORLD space, after the node rotation); forcing local +z here would flip an upside-down
    node's face after the caller had already oriented it.
    """
    c = quad.corners
    best = (1e-12, (1.0, 0.0, 0.0))
    for a, b in zip(c, list(c[1:]) + c[:1]):
        e = vsub(b, a)
        if vlen(e) > best[0]:
            best = (vlen(e), e)
    u = vnorm(best[1], 'quad longest edge')
    n = vnorm(quad.normal, 'quad normal')
    v = vnorm(vcross(n, u), 'quad v axis')
    u = vnorm(vcross(v, n), 'quad u axis')
    center = tuple(sum(p[i] for p in c) / float(len(c)) for i in range(3))
    us = [vdot(vsub(p, center), u) for p in c]
    vs = [vdot(vsub(p, center), v) for p in c]
    ns = [vdot(vsub(p, center), n) for p in c]
    # A rectangle has corners at (+-hu, +-hv).  The residual is how far each corner is from
    # one of those four combinations; a non-planar quad's plane error is included too.
    hu = (max(us) - min(us)) / 2.0
    hv = (max(vs) - min(vs)) / 2.0
    err = max(ns) - min(ns)
    for du, dv in zip(us, vs):
        err = max(err, abs(abs(du) - hu), abs(abs(dv) - hv))
    return center, u, v, n, (hu, hv), err


def _clip_halfplane(poly, axis: int, bound: float, keep_greater: bool):
    """Sutherland-Hodgman against one axis-aligned half-plane, in 2D."""
    out = []
    if not poly:
        return out
    for i, p in enumerate(poly):
        q = poly[(i + 1) % len(poly)]
        pin = p[axis] >= bound if keep_greater else p[axis] <= bound
        qin = q[axis] >= bound if keep_greater else q[axis] <= bound
        if pin:
            out.append(p)
        if pin != qin:
            d = q[axis] - p[axis]
            if abs(d) > 1e-15:
                t = (bound - p[axis]) / d
                out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
    return out


def _convex_2d(poly) -> bool:
    """True when every consecutive cross product has the same sign (a convex/simple polygon)."""
    if len(poly) < 3:
        return False
    sign = 0
    for i in range(len(poly)):
        a, b, c = poly[i], poly[(i + 1) % len(poly)], poly[(i + 2) % len(poly)]
        cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(cross) <= 1e-12:
            continue
        s = 1 if cross > 0 else -1
        if sign and s != sign:
            return False
        sign = s
    return True


def slice_polygon(corners: Sequence[Vec3], u: Vec3, v: Vec3, n: Vec3,
                  center: Vec3, count: int):
    """Cover a convex planar polygon with `count` rectangles in its own plane.

    The strips are cut along the LONGER local axis, and each strip uses the full extent of
    the other axis inside that strip.  The union therefore COVERS the polygon (no invisible
    holes) and over-covers only by the staircase between strips, which shrinks as 1/count.

    This is the honest answer for a trapezoid: a thin box cannot be one, and a single AABB
    over-covers by up to half the shape.  `--slice 8` on a NAV staircase gives a boundary
    error of a few centimetres instead of tens.  A true trapezoid still needs a triangle/
    convex collider (the blob writer, FINDINGS 9H.45/9H.114 route 2).
    """
    if count < 2 or len(corners) < 3:
        return []
    pts = [(vdot(vsub(p, center), u), vdot(vsub(p, center), v)) for p in corners]
    # Slice the axis with the larger extent: the strips are then thinner, and the staircase
    # error is smaller for the same count.
    ext = (max(p[0] for p in pts) - min(p[0] for p in pts),
           max(p[1] for p in pts) - min(p[1] for p in pts))
    axis = 0 if ext[0] >= ext[1] else 1
    other = 1 - axis
    lo = min(p[axis] for p in pts)
    hi = max(p[axis] for p in pts)
    step = (hi - lo) / count
    out = []
    for i in range(count):
        a, b = lo + i * step, lo + (i + 1) * step
        clipped = _clip_halfplane(pts, axis, a, True)
        clipped = _clip_halfplane(clipped, axis, b, False)
        if len(clipped) < 3:
            continue
        omin = min(p[other] for p in clipped)
        omax = max(p[other] for p in clipped)
        c_axis = (a + b) * 0.5
        c_other = (omin + omax) * 0.5
        cu, cv = (c_axis, c_other) if axis == 0 else (c_other, c_axis)
        hu = (b - a) * 0.5
        hv = (omax - omin) * 0.5
        c = vadd(center, vadd(vmul(u, cu), vmul(v, cv)))
        # Keep the plane: `center` is already on it.
        out.append((c, hu, hv))
    return out




@dataclass
class Primitive:
    kind: str                            # "walkable" | "blocker"
    node: str
    center: Vec3
    rotation: Quat
    half_extents: Vec3
    aabb_center: Vec3
    aabb_half_extents: Vec3
    approx: bool = False
    why: str = ''
    aabb_approx: bool = False

    def as_dict(self) -> dict:
        return {
            'kind': self.kind,
            'node': self.node,
            'center': [round(v, 6) for v in self.center],
            'rotation': [round(v, 6) for v in self.rotation],
            'half_extents': [round(v, 6) for v in self.half_extents],
            'aabb_center': [round(v, 6) for v in self.aabb_center],
            'aabb_half_extents': [round(v, 6) for v in self.aabb_half_extents],
            'approx': self.approx,
            'aabb_approx': self.aabb_approx,
            'why': self.why,
        }


@dataclass
class NodeFrame:
    """A node's final level transform, in the engine's frame and units."""
    t: Vec3
    q: Quat
    s: Vec3


def node_frame(node: dict, pos_deg: int, mesh_deg: int) -> NodeFrame:
    """The same T/Q/S the level record receives (before snap_level_to_grid)."""
    t = to_engine_position(list(node.get('translation', [0.0, 0.0, 0.0])), pos_deg)
    q = to_engine_rotation(list(node.get('rotation', [0.0, 0.0, 0.0, 1.0])),
                           pos_deg, -mesh_deg)
    s = placed_scale(node, pos_deg)
    return NodeFrame(tuple(t), tuple(q), tuple(s))


def apply_grid(v: Vec3, grid: Optional[dict]) -> Vec3:
    """`snap_level_to_grid` in one place: add snap, then scale x/y, leave z.

    `grid.json` records [dx, dy] only; a third element is accepted so a future level that
    snaps in z (the marker root's height) can be carried without changing the format.
    """
    if not grid:
        return v
    snap = grid.get('snap') or [0.0, 0.0, 0.0]
    scale = grid.get('scale') or [1.0, 1.0]
    dx, dy = float(snap[0]), float(snap[1])
    dz = float(snap[2]) if len(snap) > 2 else 0.0
    fx, fy = float(scale[0]), float(scale[1])
    return ((v[0] + dx) * fx, (v[1] + dy) * fy, v[2] + dz)


def scaled_local(p: Vec3, s: Vec3, grid: Optional[dict]) -> Vec3:
    """Mesh-local engine vertex -> local space after the node scale and the grid scale.

    The engine applies `T * R * (S * mesh)`, and `snap_level_to_grid` multiplies the record's
    LOCAL scale vector by the grid factors.  So the grid belongs here, in local space, not on
    the finished world box.
    """
    g = (1.0, 1.0, 1.0)
    if grid:
        gs = grid.get('scale') or [1.0, 1.0]
        g = (float(gs[0]), float(gs[1]), 1.0)
    return (p[0] * s[0] * g[0], p[1] * s[1] * g[1], p[2] * s[2] * g[2])


def world_from_local(p: Vec3, frame: NodeFrame, grid: Optional[dict]) -> Vec3:
    return vadd(apply_grid(frame.t, grid), quat_rotate(frame.q, p))



def primitives_for_node(js: dict, node: dict, pos_deg: int, mesh_deg: int,
                        grid: Optional[dict], kind: str,
                        thickness: float, strict: bool,
                        allow_triangles: bool, slice_n: int = 0,
                        walkable_min_up: float = 0.01):
    """One node's `_walkable` quads or `_cbb` box, in the level's final frame.

    Returns (primitives, problems).  A problem in strict mode is fatal to the caller; in
    permissive mode it is a warning and the primitive is marked `approx`.
    """
    name = str(node.get('name', ''))
    frame = node_frame(node, pos_deg, mesh_deg)
    problems: List[str] = []
    prims: List[Primitive] = []

    if kind == 'blocker':
        lo, hi = mesh_local_bbox(js, node['mesh'], mesh_deg)
        lmin = scaled_local(lo, frame.s, grid)
        lmax = scaled_local(hi, frame.s, grid)
        # A negative scale mirrors the box; min/max then swap.  The OBB is symmetric, so use
        # the absolute extents and the transformed centre.
        lc = tuple((lmin[i] + lmax[i]) * 0.5 for i in range(3))
        lh = tuple(max(abs(lmax[i] - lmin[i]) * 0.5, 1e-3) for i in range(3))
        # A zero-thickness flat object still needs a solid box; give z the minimum.
        lh = (lh[0], lh[1], max(lh[2], max(thickness, 1e-3) * 0.5))
        c = vadd(apply_grid(frame.t, grid), quat_rotate(frame.q, lc))
        rot = canonical_quat(frame.q)
        ac, ah = aabb_of_obb(c, rot, lh)
        aabb_approx = not axis_aligned(rot)
        why = 'runtime AABB of a rotated box' if aabb_approx else ''
        prims.append(Primitive('blocker', name, c, rot, lh, ac, ah, False, why, aabb_approx))
        return prims, problems

    tris = mesh_triangles(js, node['mesh'], mesh_deg)
    if not tris:
        raise ValueError('node %r has no triangles' % name)
    # Put the triangles into the node's scaled local space first.  Quad pairing is invariant
    # under a uniform scale but NOT under a non-uniform one, and the engine's scale is
    # non-uniform; doing it here means the rectangle test judges what the engine sees.
    st = [(scaled_local(a, frame.s, grid), scaled_local(b, frame.s, grid),
           scaled_local(c, frame.s, grid)) for (a, b, c) in tris]
    quads, leftovers = extract_quads(st)
    t = apply_grid(frame.t, grid)

    def emit_rect(c_local: Vec3, u: Vec3, v: Vec3, n: Vec3,
                  hu: float, hv: float, approx: bool, why: str):
        # A degenerate strip (a sliver triangle, a clipped edge) is not a valid PhysX box.
        hu = max(hu, 1e-3)
        hv = max(hv, 1e-3)
        half = (hu, hv, max(thickness, 1e-3) * 0.5)
        c = vadd(t, quat_rotate(frame.q, c_local))
        # The top face is the visible surface: move the box down by half its thickness.
        c = vsub(c, vmul(quat_rotate(frame.q, n), half[2]))
        rot = canonical_quat(quat_mul(frame.q, quat_from_basis(u, v, n)))
        ac, ah = aabb_of_obb(c, rot, half)
        aabb_approx = not axis_aligned(rot)
        if aabb_approx:
            why = (why + '; ' if why else '') + 'runtime AABB of a rotated/sloped box'
        prims.append(Primitive('walkable', name, c, rot, half, ac, ah, approx, why, aabb_approx))

    def emit(corners: List[Vec3], approx: bool, why: str):
        try:
            n0 = vnorm(vcross(vsub(corners[1], corners[0]),
                              vsub(corners[-1], corners[0])), 'quad')
            # A mirrored node (negative determinant) flips the winding with the geometry;
            # put the author's orientation back before deciding which way the face points.
            if frame.s[0] * frame.s[1] * frame.s[2] < 0.0:
                n0 = vmul(n0, -1.0)
            if quat_rotate(frame.q, n0)[2] < walkable_min_up:
                # Not a surface the player can stand on: a wall, an underside, a ceiling.
                # `_walkable` means UPWARD-FACING; a solid prop marked with it must not emit
                # its sides and bottom as invisible floors.
                return
            q = Quad(corners=corners, normal=n0)
            c_local, u, v, n, hv, err = quad_axes(q)
        except (ValueError, IndexError) as exc:
            problems.append('%s: %s' % (name, exc))
            return
        # A non-planar quad cannot be followed by a flat box at all, even with slicing; the
        # plane it would sit on is a fiction.  This is separate from rectangle-ness.
        ns = [vdot(vsub(p, c_local), n) for p in corners]
        if max(ns) - min(ns) > RECT_TOL:
            if strict:
                problems.append('%s: quad is not planar (%.4g off a plane); a flat collider '
                                'cannot follow it' % (name, max(ns) - min(ns)))
                return
            approx = True
            why = (why + '; ' if why else '') + 'non-planar quad (%.3g)' % (max(ns) - min(ns))
        if err <= RECT_TOL:
            emit_rect(c_local, u, v, n, hv[0], hv[1], approx, why)
            return
        # NON-RECTANGULAR.  Slicing is the explicit approximation: `slice_n` thin rectangles
        # cover the polygon without a hole and over-cover only by the staircase between
        # strips.  A single AABB (slice_n == 0, permissive) is the fallback; strict refuses.
        pts2 = [(vdot(vsub(p, c_local), u), vdot(vsub(p, c_local), v)) for p in corners]
        if slice_n >= 2 and _convex_2d(pts2):
            strips = slice_polygon(corners, u, v, n, c_local, slice_n)
            if strips:
                note = (why + '; ' if why else '') + \
                    'sliced %d ways (non-rect %.3g)' % (slice_n, err)
                for (sc, shu, shv) in strips:
                    emit_rect(sc, u, v, n, shu, shv, True, note)
                return
        if strict:
            problems.append('%s: quad is %.4g off a rectangle (a thin box would over-cover '
                            'it); split it into rectangles, pass --slice N, or pass '
                            '--allow-non-rect' % (name, err))
            return
        approx = True
        why = (why + '; ' if why else '') + 'non-rectangular quad (%.3g)' % err
        emit_rect(c_local, u, v, n, hv[0], hv[1], approx, why)

    for quad in quads:
        emit(quad.corners, False, '')
    for tri in leftovers:
        if slice_n >= 2:
            emit(list(tri), True, 'lone triangle sliced %d ways' % slice_n)
        elif allow_triangles:
            # Route the lone triangle through `emit`: it applies the same upward-facing
            # filter and (with strict off) the same in-plane AABB as every other face.  The
            # old hand-rolled AABB here skipped the filter, so a downward triangle became an
            # invisible floor.
            emit(list(tri), True, 'lone triangle approximated by its AABB')
        else:
            problems.append('%s: a triangle has no coplanar partner, so it cannot become a '
                            '4-vertex plane (%.2f, %.2f, %.2f); use quads or pass '
                            '--allow-triangles / --slice N' % ((name,) + tuple(tri[0])))
    return prims, problems



def marker_families(js: dict) -> Dict[str, set]:
    """The `_walkable` / `_cbb` families declared anywhere in the scene (masters included)."""
    out = {'walkable': set(), 'blocker': set()}
    for node in js.get('nodes', []):
        name = str(node.get('name', ''))
        if has_marker(name, '_walkable'):
            out['walkable'].add(node_family(name))
        if has_marker(name, '_cbb'):
            out['blocker'].add(node_family(name))
    return out


def placed_nodes(js: dict, include_masters: bool = False,
                 cull: Optional[dict] = None) -> List[dict]:
    """The nodes the level actually places, by the same rules level_from_glb uses.

    A `LIB_` MASTER is a palette source, not a placement (its instances are placed); a
    `gauntlet_instanced` host is not placed for the same reason.  `NAV_` nodes ARE included
    here: they are collision proxies, and a `NAV_..._walkable` mesh is exactly the input a
    `_walkable` marker wants.  The level builder skips NAV nodes as VISUAL units; this file
    does not, because it is not building visual units.  A NAV *master* is included too
    (`gauntlet_nav`): its original box must be emitted alongside its mirrors, otherwise the
    master's rail/plank marker silently vanishes and only the mirrors collide.
    """
    nodes = js.get('nodes', [])
    instance_sources = set()
    duplicate_copies = set()
    for n in nodes:
        ex = n.get('extras') or {}
        src = ex.get('gauntlet_instance_of')
        if src and str(src).upper().startswith('LIB_'):
            instance_sources.add(str(src))
        if src and not str(src).upper().startswith('LIB_') \
                and not ex.get('gauntlet_instance_content'):
            duplicate_copies.add(str(n.get('name', '')))
    out = []
    for n in nodes:
        if 'mesh' not in n:
            continue
        name = str(n.get('name', ''))
        if ignored_node(name):
            continue
        ex = n.get('extras') or {}
        if ex.get('gauntlet_master') and not include_masters:
            # NAV_ markers are collision inputs, not palette visuals.  A master NAV marker
            # must still contribute its original box; otherwise only its non-master mirrors
            # are emitted and the original rail/plank markers vanish from the proxy map.
            if not ex.get('gauntlet_nav'):
                continue
        if ex.get('gauntlet_instanced') or name in instance_sources or name in duplicate_copies:
            continue
        if cull:
            t = to_engine_position(list(n.get('translation', [0.0, 0.0, 0.0])),
                                   int(cull.get('pos_deg', 0)))
            origin = cull.get('origin') or [0.0, 0.0]
            ox, oy = float(origin[0]), float(origin[1])
            lim_x = float(cull['cells_ew']) * float(cull['cell_units'])
            lim_y = float(cull['cells_ns']) * float(cull['cell_units'])
            if not ((ox - 1e-3) <= t[0] <= (ox + lim_x + 1e-3)
                    and (oy - lim_y - 1e-3) <= t[1] <= (oy + lim_y + 1e-3)):
                continue
        out.append(n)
    return out


def build_primitives(js: dict, pos_deg: int, mesh_deg: int,
                     grid: Optional[dict] = None,
                     walkable_thickness: float = 0.05,
                     cbb_min_thickness: float = 0.05,
                     strict: bool = True,
                     allow_triangles: bool = False,
                     allow_non_rect: bool = False,
                     include_masters: bool = False,
                     cull: Optional[dict] = None,
                     slice_n: int = 0,
                     walkable_min_up: float = 0.01):
    """Every marked placement's primitive, plus problems and a summary for the build log."""
    fams = marker_families(js)
    nodes = placed_nodes(js, include_masters=include_masters, cull=cull)
    prims: List[Primitive] = []
    problems: List[str] = []
    stats = {'nodes': 0, 'walkable': 0, 'blocker': 0, 'approx': 0, 'aabb_approx': 0,
             'walkable_nodes': 0, 'blocker_nodes': 0,
             'families': {k: sorted(v) for k, v in fams.items()}}
    for node in nodes:
        name = str(node.get('name', ''))
        fam = node_family(name)
        kind = None
        if fam in fams['walkable'] or has_marker(name, '_walkable'):
            kind = 'walkable'
        elif fam in fams['blocker'] or has_marker(name, '_cbb'):
            kind = 'blocker'
        if kind is None:
            continue
        stats['nodes'] += 1
        try:
            got, probs = primitives_for_node(
                js, node, pos_deg, mesh_deg, grid, kind,
                walkable_thickness if kind == 'walkable' else cbb_min_thickness,
                strict and not allow_non_rect and not allow_triangles,
                allow_triangles, slice_n, walkable_min_up)
        except Exception as exc:
            problems.append('%s: %s' % (name, exc))
            continue
        prims.extend(got)
        problems.extend(probs)
        if kind == 'walkable' and not got:
            # Only add the no-up explanation when the node's own pass did not already say
            # something more specific (a lone triangle, a non-planar quad, ...).
            if not probs:
                problems.append('%s: no upward-facing quads (min-up %.3g); is the mesh '
                                'reversed or a solid prop marked _walkable?'
                                % (name, walkable_min_up))
            continue
        if kind == 'walkable':
            stats['walkable_nodes'] += 1
            stats['walkable'] += len(got)
        else:
            stats['blocker_nodes'] += 1
            stats['blocker'] += len(got)
        stats['approx'] += sum(1 for p in got if p.approx)
        stats['aabb_approx'] += sum(1 for p in got if p.aabb_approx)
    return prims, problems, stats



def manifest(prims: Sequence[Primitive], level: str, stats: dict,
             spawn: Optional[dict] = None) -> dict:
    return {
        '_comment': ('Collision authored from the GLB names.  kind "walkable" = a thin box on '
                     'the visible top of a 4-vertex plane; "blocker" = an object bbox.  '
                     'center/half_extents/rotation are the oriented box; aabb_* is what a '
                     'runtime spawn_box without a rotation can use.'),
        'level': level,
        'spawn': spawn or {},
        'stats': stats,
        'primitives': [p.as_dict() for p in prims],
    }


def write_json(doc: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + '\n')


def template_hull(path) -> Tuple[Vec3, Vec3]:
    """The template mesh bbox as (center, extents) - the box a fitted collider uses.

    Read from the template's own first mesh block, the same source `unit_physics.py` prints;
    a unit's collider is the template hull, not the body (FINDINGS 9H.46/9H.48).
    """
    from unit_physics import first_mesh_bbox
    lo, hi, _tail = first_mesh_bbox(Path(path).read_bytes())
    center = tuple((lo[i] + hi[i]) * 0.5 for i in range(3))
    ext = tuple(hi[i] - lo[i] for i in range(3))
    return center, ext


def proxy_placements(prims: Sequence[Primitive], walkable_unit: str, blocker_unit: str,
                     walkable_hull: Tuple[Vec3, Vec3],
                     blocker_hull: Tuple[Vec3, Vec3]) -> List[dict]:
    """Turn primitives into level placements of the two zero-area proxy units.

    The native fitted collider is `hull * placement_scale + 2*SKIN` wide (9H.46).  To make
    it exactly the primitive's box, solve

        scale = (desired_extent - 2*SKIN) / hull_extent

    and put the placement so the hull centre lands on the primitive centre:

        t = primitive_centre - R * (scale * hull_centre)

    A hull axis of zero (the floor's z) cannot be scaled; its collider is the 0.025 skin,
    which is exactly the thin walkable box.  This is the rotation-capable replacement for
    `PhysicsWorld.spawn_box`'s AABB (which cannot represent a yawed rail/stair step).
    """
    out: List[dict] = []
    for p in prims:
        if p.kind == 'walkable':
            unit, (hc, he) = walkable_unit, walkable_hull
        else:
            unit, (hc, he) = blocker_unit, blocker_hull
        desired = [2.0 * p.half_extents[i] for i in range(3)]
        scale = []
        for i in range(3):
            if he[i] <= 1e-6:
                scale.append(1.0)                 # the skin defines this axis
            else:
                scale.append(max(1e-3, (desired[i] - 2.0 * SKIN) / he[i]))
        local = tuple(scale[i] * hc[i] for i in range(3))
        t = vsub(p.center, quat_rotate(p.rotation, local))
        out.append({
            'unit': unit,
            'position': [round(v, 6) for v in t],
            'rotation': [round(v, 6) for v in p.rotation],
            'scale': [round(v, 6) for v in scale],
            'node': p.node,
            'kind': p.kind,
        })
    return out


def write_proxy_map(instances: Sequence[dict], path: Path, level: str = '') -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        '_comment': ('Oriented collision proxies: one level record per primitive, using the '
                     'zero-area line-body units.  position/rotation/scale are PRE-grid; '
                     'snap_level_to_grid applies the piece transform to them with the level.'),
        'level': level,
        'instances': list(instances),
    }, indent=2) + '\n')



def _lua_num(v: float) -> str:
    s = ('%.6f' % float(v)).rstrip('0').rstrip('.')
    return '0' if s in ('', '-0') else s


def write_lua(doc: dict, path: Path) -> None:
    """A Lua table the collision mod can `Mods.file.dofile`.

    Short keys keep a 2,000-box level readable: k=kind, n=node, p=center, q=rotation,
    h=oriented half-extents, a=AABB centre, b=AABB half-extents, x=source approximation,
    y=AABB approximation (true when the runtime box cannot represent the source rotation).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ['-- generated by scripts/build_collision_map.py - do not edit by hand',
             'return {',
             '  level = %s,' % json.dumps(doc.get('level', ''), ensure_ascii=False),
             '  spawn = {']
    spawn = doc.get('spawn') or {}
    for key in sorted(spawn):
        val = spawn[key]
        if isinstance(val, bool):
            lines.append('    %s = %s,' % (key, 'true' if val else 'false'))
        elif isinstance(val, str):
            lines.append('    %s = %s,' % (key, json.dumps(val, ensure_ascii=False)))
        else:
            lines.append('    %s = %s,' % (key, _lua_num(float(val))))
    lines += ['  },', '  primitives = {']
    for p in doc['primitives']:
        lines.append(
            '    {k=%s,n=%s,p={%s},q={%s},h={%s},a={%s},b={%s},x=%s,y=%s},' % (
                json.dumps(p['kind'], ensure_ascii=False),
                json.dumps(p['node'], ensure_ascii=False),
                ','.join(_lua_num(v) for v in p['center']),
                ','.join(_lua_num(v) for v in p['rotation']),
                ','.join(_lua_num(v) for v in p['half_extents']),
                ','.join(_lua_num(v) for v in p['aabb_center']),
                ','.join(_lua_num(v) for v in p['aabb_half_extents']),
                'true' if p.get('approx') else 'false',
                'true' if p.get('aabb_approx') else 'false'))
    lines += ['  },', '}', '']
    path.write_text('\n'.join(lines))


def sanitize_level_name(level: str) -> str:
    """`modules/d01_hub_room/custom_duckomp_room` -> a safe Lua file stem."""
    s = re.sub(r'[^A-Za-z0-9_.-]+', '_', (level or '').strip().strip('/'))
    return s or 'level'



# ---------------------------------------------------------------------------------------------
# selftest: a synthetic GLB whose answers are known by hand
# ---------------------------------------------------------------------------------------------

def _fixture(name: str, positions: Sequence[Sequence[float]],
             indices: Sequence[int], node_extra: Optional[dict] = None) -> dict:
    """One-triangle-mesh GLB-shaped dict, with the accessors a real export would carry."""
    pos = [float(v) for p in positions for v in p]
    pos_bytes = struct.pack('<%df' % len(pos), *pos)
    idx_bytes = struct.pack('<%dH' % len(indices), *indices)
    js = {
        'accessors': [
            {'type': 'VEC3', 'componentType': 5126, 'count': len(positions), 'bufferView': 0},
            {'type': 'SCALAR', 'componentType': 5123, 'count': len(indices), 'bufferView': 1},
        ],
        'bufferViews': [
            {'byteOffset': 0, 'byteLength': len(pos_bytes)},
            {'byteOffset': len(pos_bytes), 'byteLength': len(idx_bytes)},
        ],
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0}, 'indices': 1}]}],
        'nodes': [dict({'name': name, 'mesh': 0}, **(node_extra or {}))],
        '_bin': pos_bytes + idx_bytes,
    }
    return js


def _close(a, b, tol=1e-5) -> bool:
    if hasattr(a, '__len__'):
        return len(a) == len(b) and all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))
    return abs(float(a) - float(b)) <= tol


def selftest() -> int:
    """Assert the cases the algorithm must get right; no files, no game, no GLB."""
    quad_pos = [(-2, -1, 0), (2, -1, 0), (2, 1, 0), (-2, 1, 0)]
    quad_idx = [0, 1, 2, 0, 2, 3]
    js = _fixture('Floor_walkable', quad_pos, quad_idx)
    prims, problems, stats = build_primitives(js, 0, 0, None)
    assert not problems, problems
    assert len(prims) == 1 and stats['walkable'] == 1, (prims, stats)
    p = prims[0]
    assert p.kind == 'walkable' and not p.approx, p
    assert _close(p.half_extents, (2.0, 1.0, 0.025)), p.half_extents
    assert _close(p.center, (0.0, 0.0, -0.025)), p.center
    assert _close(p.rotation, (0.0, 0.0, 0.0, 1.0), 1e-6), p.rotation
    assert not p.aabb_approx, p
    print('  walkable quad      : 1 plane, half %s, centre %s  OK'
          % (p.half_extents, p.center))

    # A cube: 8 corners, 12 triangles, one `_cbb` bbox.
    cube = [(-0.5, -0.5, -0.5), (0.5, -0.5, -0.5), (0.5, 0.5, -0.5), (-0.5, 0.5, -0.5),
            (-0.5, -0.5, 0.5), (0.5, -0.5, 0.5), (0.5, 0.5, 0.5), (-0.5, 0.5, 0.5)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    js = _fixture('Crate_cbb', cube, [i for f in faces for i in f])
    prims, problems, stats = build_primitives(js, 0, 0, None)
    assert not problems, problems
    assert len(prims) == 1 and stats['blocker'] == 1, (prims, stats)
    p = prims[0]
    assert p.kind == 'blocker' and _close(p.half_extents, (0.5, 0.5, 0.5)), p
    assert _close(p.center, (0.0, 0.0, 0.0)), p.center
    print('  _cbb cube          : 1 bbox, half %s, centre %s  OK'
          % (p.half_extents, p.center))

    # A lone triangle cannot become a 4-vertex plane; strict mode says so, permissive mode
    # marks the AABB approximate.
    tri_pos = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
    js = _fixture('Floor_walkable', tri_pos, [0, 1, 2])
    _p, problems, _s = build_primitives(js, 0, 0, None)
    assert problems and 'no coplanar partner' in problems[0], problems
    _p, problems, _s = build_primitives(js, 0, 0, None, allow_triangles=True)
    assert not problems and len(_p) == 1 and _p[0].approx, (_p, problems)
    print('  lone triangle      : strict refuses, permissive approximates  OK')

    # A downward-facing quad is not a walkable surface.  The default min-up skips it and
    # reports why; a negative min-up keeps it for a diagnostic.
    quad_down = [(-2, -1, 0), (-2, 1, 0), (2, 1, 0), (2, -1, 0)]
    js = _fixture('Floor_walkable', quad_down, quad_idx)
    prims, problems, _s = build_primitives(js, 0, 0, None)
    assert not prims and problems and 'no upward-facing quads' in problems[0], (prims, problems)
    prims, problems, _s = build_primitives(js, 0, 0, None, walkable_min_up=-1.0)
    assert not problems and len(prims) == 1, (prims, problems)
    print('  downward quad      : skipped by default, kept with min-up -1  OK')

    # A SOLID prop marked _walkable must contribute only its TOP face.  This is the case the
    # author will hit if they mark a plank/box instead of a surface: six faces, one useful.
    js = _fixture('Crate_walkable', cube, [i for f in faces for i in f])
    prims, problems, stats = build_primitives(js, 0, 0, None)
    assert not problems, problems
    assert len(prims) == 1, ('expected only the top face, got %d' % len(prims))
    p = prims[0]
    assert _close(p.half_extents, (0.5, 0.5, 0.025)), p.half_extents
    assert _close(p.center, (0.0, 0.0, 0.475)), p.center
    print('  solid _walkable    : only the top face emitted  OK')

    # The grid is applied in LOCAL space, exactly as snap_level_to_grid does.
    quad_pos = [(-2, -1, 0), (2, -1, 0), (2, 1, 0), (-2, 1, 0)]
    js = _fixture('Floor_walkable', quad_pos, quad_idx)
    grid = {'snap': [1.0, 2.0], 'scale': [2.0, 0.5], 'cells': 'fill_x'}
    prims, problems, _s = build_primitives(js, 0, 0, grid)
    assert not problems, problems
    p = prims[0]
    assert _close(p.center, (2.0, 1.0, -0.025)), p.center
    assert _close(p.half_extents, (4.0, 0.5, 0.025)), p.half_extents
    print('  grid snap + scale  : centre %s, half %s  OK' % (p.center, p.half_extents))

    # A 90-degree yaw: the OBB keeps its rotation, the AABB swaps x/y.
    import math as _math
    s = _math.sin(_math.radians(45.0))
    js = _fixture('Floor_walkable', quad_pos, quad_idx,
                  {'translation': [5.0, 0.0, 0.0], 'rotation': [0.0, 0.0, s, s]})
    prims, problems, _s = build_primitives(js, 0, 0, None)
    assert not problems, problems
    p = prims[0]
    assert _close(p.center, (5.0, 0.0, -0.025), 1e-4), p.center
    assert _close(p.aabb_half_extents, (1.0, 2.0, 0.025), 1e-4), p.aabb_half_extents
    assert not p.aabb_approx, 'a 90-degree yaw is exact for a world AABB'
    print('  90 deg yaw         : OBB %s, AABB %s  OK'
          % (p.half_extents, p.aabb_half_extents))

    # ORIENTED PROXY MATH: the record's position + scale*hull_centre must reconstruct the
    # primitive centre exactly, and the fitted box must recover the primitive half extents.
    hull = ((2.0, 0.42, 3.0), (4.0, 1.16, 6.0))
    p = Primitive('blocker', 'rail', (10.0, 5.0, 2.0), (0.0, 0.0, 0.0, 1.0),
                  (3.0, 0.2, 1.5), (0.0, 0.0, 0.0), (3.0, 0.2, 1.5))
    inst = proxy_placements([p], 'walk', 'block', hull, hull)[0]
    local = [inst['scale'][i] * hull[0][i] for i in range(3)]
    centre = vadd(inst['position'], quat_rotate(inst['rotation'], local))
    half = [hull[1][i] * 0.5 * inst['scale'][i] + SKIN if hull[1][i] > 1e-6 else SKIN
            for i in range(3)]
    assert _close(centre, p.center, 1e-5), (centre, p.center)
    assert _close(half, p.half_extents, 1e-5), (half, p.half_extents)
    floor_hull = ((4.0, 4.0, 0.0), (8.0, 8.0, 0.0))
    p = Primitive('walkable', 'floor', (2.0, 3.0, 4.0), (0.0, 0.0, 0.0, 1.0),
                  (2.5, 1.5, 0.025), (0.0, 0.0, 0.0), (2.5, 1.5, 0.025))
    inst = proxy_placements([p], 'walk', 'block', floor_hull, hull)[0]
    local = [inst['scale'][i] * floor_hull[0][i] for i in range(3)]
    centre = vadd(inst['position'], quat_rotate(inst['rotation'], local))
    half = [floor_hull[1][i] * 0.5 * inst['scale'][i] + SKIN if floor_hull[1][i] > 1e-6
            else SKIN for i in range(3)]
    assert _close(centre, p.center, 1e-5), (centre, p.center)
    assert _close(half, p.half_extents, 1e-5), (half, p.half_extents)
    print('  oriented proxy     : centre and half extents reconstruct exactly  OK')

    assert sanitize_level_name('modules/d01_hub_room/custom_duckomp_room') == \
        'modules_d01_hub_room_custom_duckomp_room'
    print('  level name         : sanitized  OK')
    print('selftest: all checks passed')
    return 0

