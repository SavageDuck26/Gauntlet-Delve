#!/usr/bin/env python3
"""Build the NAV collision map from the author's NAV_ proxy meshes.

Run inside Blender:

    blender --background scene.blend --python blender_nav_map.py -- \
        <out.json> <walkable-unit-path> <blocker-unit-path>

The map contains final placements for two native, invisible level-editor units:

  * every polygon of a `NAV_..._walkable` object becomes one
    `gameobjects/level_editor/invisible_walkable` plane (one-sided walkable);
  * every connected component of every other `NAV_` object becomes one
    `gameobjects/level_editor/unwalkable` box, fitted to that component's world bbox.

Modifiers are evaluated here, so Mirror/Array results are included.  The level
gets world-space transforms (the same space the normal GLB placements use) and
the NAV meshes themselves are not built as visual units.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
if len(argv) < 3:
    raise SystemExit('usage: blender_nav_map.py -- <out.json> <walkable-unit> <blocker-unit>')
out = Path(argv[0])
walkable_unit = argv[1]
blocker_unit = argv[2]

dg = bpy.context.evaluated_depsgraph_get()


def world_verts(obj, mesh):
    mw = obj.matrix_world
    return [mw @ v.co for v in mesh.vertices]


def connected_components(mesh):
    """Polygon index groups connected through shared vertices."""
    parent = list(range(len(mesh.polygons)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        a, b = find(a), find(b)
        if a != b:
            parent[b] = a

    owner = {}
    for pi, poly in enumerate(mesh.polygons):
        for vi in poly.vertices:
            if vi in owner:
                union(pi, owner[vi])
            else:
                owner[vi] = pi
    groups = {}
    for pi in range(len(mesh.polygons)):
        groups.setdefault(find(pi), []).append(pi)
    return list(groups.values())


def plane_entry(obj, mesh, poly):
    mw = obj.matrix_world
    vs = [mw @ mesh.vertices[i].co for i in poly.vertices]
    if len(vs) < 3:
        return None
    n = (mw.to_3x3() @ poly.normal).normalized()
    if n.length < 1e-8:
        return None
    # Pick a plane axis from the longest edge; falling back to X/Y for a
    # degenerate polygon.
    edge = None
    for a, b in zip(vs, vs[1:] + vs[:1]):
        e = b - a
        e = e - n * e.dot(n)
        if e.length > 1e-7 and (edge is None or e.length > edge.length):
            edge = e
    if edge is None:
        edge = Vector((1, 0, 0)) - n * n.x
        if edge.length < 1e-7:
            edge = Vector((0, 1, 0)) - n * n.y
    u = edge.normalized()
    v = n.cross(u).normalized()
    # Re-orthogonalise in case the polygon is not perfectly planar.
    u = v.cross(n).normalized()
    proj_u = [(p - vs[0]).dot(u) for p in vs]
    proj_v = [(p - vs[0]).dot(v) for p in vs]
    su = max(proj_u) - min(proj_u)
    sv = max(proj_v) - min(proj_v)
    if su < 1e-6 or sv < 1e-6:
        return None
    centre = vs[0] + u * ((max(proj_u) + min(proj_u)) / 2.0) \
        + v * ((max(proj_v) + min(proj_v)) / 2.0)
    rot = Matrix((u, v, n)).transposed()
    q = rot.to_quaternion()
    # Blender stores (w,x,y,z); .level records and this JSON use (x,y,z,w).
    q_xyzw = [q.x, q.y, q.z, q.w]
    return {
        'unit': walkable_unit,
        'name': obj.name,
        'position': [round(float(c), 6) for c in centre],
        'rotation': [round(float(c), 6) for c in q_xyzw],
        'scale': [round(float(su / 8.0), 6), round(float(sv / 8.0), 6), 1.0],
    }


def blocker_entry(obj, mesh, polys):
    mw = obj.matrix_world
    verts = []
    for pi in polys:
        for vi in mesh.polygons[pi].vertices:
            verts.append(mw @ mesh.vertices[vi].co)
    if not verts:
        return None
    lo = [min(v[i] for v in verts) for i in range(3)]
    hi = [max(v[i] for v in verts) for i in range(3)]
    size = [hi[i] - lo[i] for i in range(3)]
    if min(size) < 1e-6:
        return None
    # Native gameobjects/level_editor/unwalkable is a 1x1x1 box with its
    # local z in [-1, 0]; put its top at the component's top.
    return {
        'unit': blocker_unit,
        'name': obj.name,
        'position': [round(float(lo[0]), 6), round(float(lo[1]), 6), round(float(hi[2]), 6)],
        'rotation': [0.0, 0.0, 0.0, 1.0],
        'scale': [round(float(size[i]), 6) for i in range(3)],
    }


items = []
for obj in sorted(bpy.data.objects, key=lambda o: o.name):
    if obj.type != 'MESH' or not obj.name.startswith('NAV_'):
        continue
    if 'camera' in obj.name.lower():
        # NAV_camera_node is a CAMERA-VOLUME marker, not a collision proxy: level_from_glb turns
        # it into a native gameobjects/room_marker/room_marker with camera_marker=true.  Treating
        # it as a blocker here would put an invisible wall in the middle of the quilt.
        continue
    if obj.hide_viewport or obj.hide_render:
        continue
    eo = obj.evaluated_get(dg)
    mesh = eo.to_mesh()
    if mesh is None or not mesh.polygons:
        if mesh:
            eo.to_mesh_clear()
        continue
    if '_walkable' in obj.name.lower():
        for poly in mesh.polygons:
            ent = plane_entry(obj, mesh, poly)
            if ent:
                items.append(ent)
    else:
        for comp in connected_components(mesh):
            ent = blocker_entry(obj, mesh, comp)
            if ent:
                items.append(ent)
    eo.to_mesh_clear()

doc = {
    'walkable_unit': walkable_unit,
    'blocker_unit': blocker_unit,
    'instances': items,
}
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(doc, indent=2) + '\n')
print('NAV MAP %d placement(s) -> %s' % (len(items), out))
for ent in items:
    print('  %-24s %-12s t=%s s=%s' %
          (ent['name'], 'walkable' if ent['unit'] == walkable_unit else 'blocker',
           ent['position'], ent['scale']))
