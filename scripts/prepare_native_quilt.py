#!/usr/bin/env python3
"""Prepare a native-asset campaign scene for a quilt build (Blender side).

    blender -b <source.blend> -P scripts/prepare_native_quilt.py -- <spec.json>

WHY THIS EXISTS.  A scene scraped from a shipped level is not a piece: it holds the
whole level (all of its vertical levels, its prop palette and the rooms next door), and
every game asset is split into one Blender object per mesh primitive - an urn is four
objects, a door frame seven.  The level writer places ONE record per node, so shipping
the scrape verbatim would place the same urn four times and the same door frame seven
times.

This pass does the four things that are specific to a native-only piece, before the
GLB is exported:

  1. CROP     keep the objects whose world bounds intersect the piece box;
  2. DEDUPE   one object per (native base name, world position) - the parts of a
              composite asset all share their origin, so the first one stands for the
              whole native unit;
  3. CLONE    add the pieces the scene uses but does not contain (the keydoor that
              lives in the scene's east doorway, a wall that closes an open cell edge)
              by copying a native object of the same kind, so the copy still maps to a
              game unit;
  4. SHIFT    put the piece's west/south corner on (0, 0) and its floor on z = 0, which
              is the cell corner the dungeon places a quilt piece by.

The scene is written to `work_blend`; the source blend is never modified.

The spec is the same JSON the driver (`build_native_quilt.py`) reads.  Only the keys
below are used here:

    source_blend, work_blend
    crop            [x0, x1, y0, y1, z0, z1]   world box to keep
    crop_margin     units of slack around the box (default 2)
    floor_z         the z the piece's walkable floor should end up on (normally the
                    floor objects' own z, so the shift puts it at 0)
    drop            family names to leave out entirely
    drop_near       [{base, near, radius}] positional drops - a door run is several copies
                    of one unit, so replacing one doorway means dropping the copies inside it
    extra_copies    [{name, source_base, source_near, loc, rot_z_deg?, shift_local?}]

`shift_local` is in the native mesh's own frame (x = width, y = -height, z = thickness
for the game's Y-up assets); it is how the 2.2-unit keydoor is centred in the 4.4-unit
door frame it is cloned from.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector


def base_name(node_name: str) -> str:
    """The same identity rule every tool in the pipeline uses (level_from_glb.base_name)."""
    name = node_name
    if name[:4].upper() == 'LIB_':
        name = name[4:]
    name = re.sub(r'(?i)_cbb(?=_|$)', '', name)
    while True:
        before = name
        if '#' in name:
            name = name.rsplit('#', 1)[0]
        head, _, tail = name.rpartition('.')
        if tail.isdigit() and head:
            name = head
        if name == before:
            break
    return name


def world_bbox(obj):
    pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    return (Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))),
            Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))))


def fully_inside(lo: Vector, hi: Vector, box, margin_xy: float, margin_z: float) -> bool:
    """The whole object has to fit, not merely touch the crop.

    A big decal or a prop that merely overlaps the box's edge would otherwise add
    units of foreign geometry to the piece (and a palette parked beside the room would
    come along with it).  A boundary wall has to be allowed to straddle the cell edge,
    which is what the small XY margin is for; the Z margin is wider because the crypt
    platform's border and pillar blocks sit a unit below the walking surface.
    """
    x0, x1, y0, y1, z0, z1 = box
    return (x0 - margin_xy <= lo.x and hi.x <= x1 + margin_xy and
            y0 - margin_xy <= lo.y and hi.y <= y1 + margin_xy and
            z0 - margin_z <= lo.z and hi.z <= z1 + margin_z)


def origin_inside(obj, box, margin_xy: float, margin_z: float) -> bool:
    """The placement origin is what the level writes, so it has to be in the box too.

    A prop whose mesh hangs inside the crop but whose origin sits a unit beyond it
    would otherwise become a placement outside the piece (and drag the piece's whole
    cell snap with it).
    """
    x0, x1, y0, y1, z0, z1 = box
    x, y, z = obj.location
    return (x0 - margin_xy <= x <= x1 + margin_xy and
            y0 - margin_xy <= y <= y1 + margin_xy and
            z0 - margin_z <= z <= z1 + margin_z)


def main() -> int:
    argv = sys.argv
    if '--' not in argv:
        raise SystemExit('usage: blender -b <source.blend> -P prepare_native_quilt.py -- <spec.json>')
    args = argv[argv.index('--') + 1:]
    if not args:
        raise SystemExit('prepare_native_quilt: no spec.json after --')
    spec_path = Path(args[0]).expanduser().resolve()
    spec = json.loads(spec_path.read_text())

    source = Path(spec['source_blend']).expanduser()
    work = Path(spec['work_blend']).expanduser()
    if not source.is_file():
        raise SystemExit('prepare_native_quilt: source blend not found: %s' % source)
    if source.resolve() == work.resolve():
        raise SystemExit('prepare_native_quilt: work_blend must differ from source_blend')

    bpy.ops.wm.open_mainfile(filepath=str(source))
    scene = bpy.context.scene

    crop = [float(v) for v in spec['crop']]
    margin_xy = float(spec.get('crop_margin', 0.6))
    margin_z = float(spec.get('crop_margin_z', 2.0))
    drop = {str(v) for v in (spec.get('drop') or [])}
    drop_near = spec.get('drop_near') or []
    floor_z = float(spec['floor_z'])

    meshes = [o for o in bpy.data.objects if o.type == 'MESH']
    total = len(meshes)
    kept = []
    outside = 0
    dropped = 0
    for obj in meshes:
        fam = base_name(obj.name)
        if fam in drop:
            dropped += 1
            continue
        # A door run is several copies of one unit; replacing one doorway with an open
        # frame means dropping the copies inside that doorway, not the whole family.
        hit = False
        for spec_drop in drop_near:
            if fam != str(spec_drop.get('base')):
                continue
            near = Vector(spec_drop.get('near') or (0.0, 0.0, 0.0))
            if (obj.location - near).length <= float(spec_drop.get('radius', 1.0)):
                hit = True
                break
        if hit:
            dropped += 1
            continue
        lo, hi = world_bbox(obj)
        if not fully_inside(lo, hi, crop, margin_xy, margin_z):
            outside += 1
            continue
        if not origin_inside(obj, crop, margin_xy, margin_z):
            outside += 1
            continue
        kept.append(obj)

    # ONE OBJECT PER (KIND, WORLD POSITION).  Composite assets are several objects that
    # share their origin, so keeping the first is keeping the native unit.  Position is
    # rounded to 1e-3 because the glTF export writes float32 and the parts agree to
    # better than that.
    seen = {}
    duplicates = 0
    unique = []
    for obj in kept:
        key = (base_name(obj.name),
               round(obj.location.x, 3), round(obj.location.y, 3), round(obj.location.z, 3))
        if key in seen:
            duplicates += 1
            continue
        seen[key] = obj.name
        unique.append(obj)

    # CLONES.  A clone is a native object copied in place, so it keeps the same mesh and
    # rotation and therefore resolves to the same game unit.  The name carries '#', which
    # base_name strips, unless the clone is meant to be its OWN kind (the keydoor).
    # CLONE BEFORE THE DELETE: the source for an open door frame can be an object outside
    # the crop (the one spare frame in the campaign scene), and the crop must not take it
    # away before it has been copied.
    extras = []
    for extra in spec.get('extra_copies') or []:
        src_fam = str(extra['source_base'])
        near = Vector(extra.get('source_near') or (0.0, 0.0, 0.0))
        candidates = [o for o in bpy.data.objects
                      if o.type == 'MESH' and base_name(o.name) == src_fam]
        if not candidates:
            print('prepare: WARNING no source object of kind %r for clone %r'
                  % (src_fam, extra.get('name')))
            continue
        src = min(candidates, key=lambda o: (o.location - near).length)
        new = src.copy()
        new.data = src.data                       # linked mesh: no duplicate geometry
        scene.collection.objects.link(new)
        new.name = str(extra['name'])
        rot_z = float(extra.get('rot_z_deg', 0.0))
        if rot_z:
            new.matrix_world = Matrix.Rotation(math.radians(rot_z), 4, 'Z') @ src.matrix_world
        new.location = Vector(extra['loc'])
        shift_local = extra.get('shift_local')
        if shift_local:
            q = new.matrix_world.to_quaternion()
            new.location += (q @ Vector((float(shift_local[0]), 0.0, 0.0)) +
                             q @ Vector((0.0, float(shift_local[1]), 0.0)) +
                             q @ Vector((0.0, 0.0, float(shift_local[2]))))
        extras.append(new)
        print('prepare: clone %-32s <- %-32s at %s%s'
              % (new.name, src.name, tuple(round(v, 3) for v in new.location),
                 (' yaw %g' % rot_z) if rot_z else ''))

    # A native player_spawn_marker for a donor-body build.  The mesh is only a placeholder:
    # the level record maps the node name to gameobjects/level_editor/player_spawn_marker,
    # so the game uses its own marker.  `at` is in the source scene's global coordinates;
    # the shift below moves it with the piece.
    spawn_spec = spec.get('spawn_marker')
    if spawn_spec:
        at = Vector(spawn_spec.get('at') or (0.0, 0.0, 0.0))
        bpy.ops.mesh.primitive_cube_add(size=float(spawn_spec.get('size', 0.5)), location=at)
        marker = bpy.context.object
        marker.name = str(spawn_spec.get('name') or 'player_spawn_marker')
        marker.data.name = marker.name + '_mesh'
        extras.append(marker)
        print('prepare: spawn marker %-24s at %s'
              % (marker.name, tuple(round(v, 3) for v in marker.location)))

    # Now the crop can take the rest away.  The clones already share their source meshes,
    # so removing a source object does not remove the clone's geometry.
    keep_names = {o.name for o in unique} | {o.name for o in extras}
    for obj in meshes:
        if obj.name not in keep_names:
            bpy.data.objects.remove(obj, do_unlink=True)

    # SHIFT.  The piece's own corner is the cell corner the dungeon places it by; its
    # floor has to be the level's z 0, not wherever the campaign room happened to sit.
    shift = Vector((-crop[0], -crop[2], -floor_z))
    for obj in list(bpy.data.objects):
        if obj.type != 'MESH':
            continue
        obj.location += shift

    bpy.context.view_layer.update()

    # Report the prepared box so the driver can prove it is the declared footprint.
    lo = Vector((1e18, 1e18, 1e18))
    hi = Vector((-1e18, -1e18, -1e18))
    families = {}
    for obj in bpy.data.objects:
        if obj.type != 'MESH':
            continue
        a, b = world_bbox(obj)
        lo = Vector((min(lo.x, a.x), min(lo.y, a.y), min(lo.z, a.z)))
        hi = Vector((max(hi.x, b.x), max(hi.y, b.y), max(hi.z, b.z)))
        fam = base_name(obj.name)
        families[fam] = families.get(fam, 0) + 1

    work.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(work))

    print('prepare: source %d mesh(es) -> %d kept, %d duplicate part(s), %d outside, %d dropped kind(s)'
          % (total, len(unique), duplicates, outside, dropped_family))
    print('prepare: %d clone(s), %d kind(s); world box %s .. %s'
          % (len(extras), len(families),
             tuple(round(v, 3) for v in lo), tuple(round(v, 3) for v in hi)))
    print('prepare: kinds %s' % ', '.join('%s x%d' % kv for kv in sorted(families.items())))
    print('prepare: wrote %s' % work)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
