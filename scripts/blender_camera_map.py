#!/usr/bin/env python3
"""Emit the camera anchors and the quilt's walkable AABB from the author's .blend.

    blender --background <scene.blend> --python scripts/blender_camera_map.py -- <out.json>

WHY THIS EXISTS.  A camera node in a level is the game's own
`gameobjects/room_marker/room_marker` unit carrying per-instance data `camera_marker = true`.
The unit's mesh is a corner-anchored 0..1 cube, so a placement's SCALE is the camera VOLUME and
its position is that volume's min corner.  The engine only selects a camera marker while the
party is inside its box (`DungeonManager:get_camera_node_at` -> `DungeonNode.distance_to`), so the
author's `NAV_camera_node` - a 0.87 m cube about 7 m above the floor - cannot be used as a volume
as authored.  The author wants the per-quilt camera to follow the party on the piece, so:

  * the node's x/z is the volume's CENTRE;
  * the volume's x/z extent is the quilt's own `_walkable` footprint (plus a margin);
  * the volume's up range covers the floor up to the camera node's height;
  * level_from_glb.py writes that as a native room_marker with camera_marker=true.

WHY A PROBE INSTEAD OF RE-EXPORTING THE GLB.  The camera node exists in the .blend, but the
working level was built from the GLB that predates the .blend save.  Re-exporting the whole scene
renumbers the realized instance nodes (362 shared nodes changed translation/mesh in the measured
export), which would rebuild the level on different unit keys.  This script reads ONLY the two
pieces of data the camera marker needs, so the visual GLB stays exactly what the working build
used.  The frame it writes is the GLB's own Y-up frame: Blender (x, y, z) -> (x, z, -y), which is
what level_from_glb expects for every node translation.

The output:

    {"nodes": [{"name": ..., "min": [x,y,z], "max": [x,y,z]}],
     "walkable": {"min": [...], "max": [...]}}

`min`/`max` are AABBs in the GLB frame.  A missing walkable section is reported and the level
builder refuses to invent a volume from nothing.
"""
import json
import sys

import bpy
from mathutils import Vector


def glb_corners(lo, hi):
    """Blender world AABB -> the GLB (Y-up) frame's AABB: (x, y, z) -> (x, z, -y)."""
    pts = []
    for mask in range(8):
        x = lo[0] if (mask >> 0) & 1 else hi[0]
        y = lo[1] if (mask >> 1) & 1 else hi[1]
        z = lo[2] if (mask >> 2) & 1 else hi[2]
        pts.append((x, z, -y))
    return ([min(p[i] for p in pts) for i in range(3)],
            [max(p[i] for p in pts) for i in range(3)])


def world_aabb(obj, dg):
    """The evaluated mesh's world AABB, or None when the object has no geometry."""
    if obj.type != 'MESH':
        return None
    eo = obj.evaluated_get(dg)
    mesh = eo.to_mesh()
    if mesh is None or not mesh.vertices:
        if mesh:
            eo.to_mesh_clear()
        return None
    mw = obj.matrix_world
    pts = [mw @ v.co for v in mesh.vertices]
    eo.to_mesh_clear()
    return ([min(p[i] for p in pts) for i in range(3)],
            [max(p[i] for p in pts) for i in range(3)])


dg = bpy.context.evaluated_depsgraph_get()
out = sys.argv[sys.argv.index('--') + 1] if '--' in sys.argv else 'camera.json'

nodes = []
walk_lo = [1e18] * 3
walk_hi = [-1e18] * 3
saw_walkable = False
for obj in sorted(bpy.data.objects, key=lambda o: o.name):
    if obj.hide_viewport or obj.hide_render:
        continue
    name = obj.name
    if 'camera' in name.lower() and name.upper().startswith('NAV_'):
        ab = world_aabb(obj, dg)
        if ab is None:
            # An Empty still anchors the volume; give it a half-metre box.
            t = obj.matrix_world.translation
            ab = ([t[0] - 0.5, t[1] - 0.5, t[2] - 0.5],
                  [t[0] + 0.5, t[1] + 0.5, t[2] + 0.5])
        lo, hi = glb_corners(*ab)
        nodes.append({'name': name, 'min': [round(v, 6) for v in lo],
                      'max': [round(v, 6) for v in hi]})
        print('[camera] anchor %-24s world AABB %s..%s' % (name, ab[0], ab[1]))
    if 'walkable' in name.lower():
        ab = world_aabb(obj, dg)
        if ab is None:
            continue
        saw_walkable = True
        lo, hi = ab
        for k in range(3):
            walk_lo[k] = min(walk_lo[k], lo[k])
            walk_hi[k] = max(walk_hi[k], hi[k])
        print('[camera] walkable %s  world AABB %s..%s' % (name, lo, hi))

doc = {'nodes': nodes}
if saw_walkable:
    lo, hi = glb_corners(walk_lo, walk_hi)
    doc['walkable'] = {'min': [round(v, 6) for v in lo],
                       'max': [round(v, 6) for v in hi]}
    print('[camera] walkable union (GLB frame) %s..%s' % (doc['walkable']['min'],
                                                         doc['walkable']['max']))
else:
    print('[camera] WARNING: no *_walkable* mesh in the scene')

with open(out, 'w') as f:
    json.dump(doc, f, indent=1)
    f.write('\n')
print('[camera] %d camera anchor(s) -> %s' % (len(nodes), out))
