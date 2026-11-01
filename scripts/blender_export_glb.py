#!/usr/bin/env python3
"""Export a .blend scene to .glb, with the settings this pipeline needs and no others.

    blender --background <scene.blend> --python scripts/blender_export_glb.py -- <out.glb>

WHY EACH SETTING MATTERS (this is the one step where a wrong flag silently ruins the level):

  export_yup=True     glTF is Y-up.  The engine is Z-up, so our tools convert positions with
                      R_x(+90) and rotations with R_x(+90) . R . R_x(-90).  Exporting Z-up
                      instead ("export_yup=False") bakes different coordinates and every
                      placement comes out on its side.
  export_apply=True   APPLY MODIFIERS at export time, never in the .blend (FINDINGS 9H.42).  A
                      curve with a geometry-nodes modifier arrives as a node with NO MESH if this
                      is off - on the Lost Mine scene that silently removed 13 Road Top sections and
                      surfaced much later, as a missing resource in the bundle.  `--no-apply`
                      restores the old behaviour for an A/B on one file.  Each node still keeps its
                      own transform, so this is not a baked export.
  export_animations=False, export_skins=False, export_morph=False
                      A level has no animation.  The exporter's animation sampling adds nodes and
                      bakes transforms into them, which the level builder would then place as
                      extra units.
  export_extras=False, export_cameras=False, export_lights=False
                      Keep the node list exactly the mesh objects the author placed.
  export_materials='EXPORT'
                      Material slots come along (the unit builder still takes the mesh only).
  use_selection=False The level IS the scene.

After writing, it re-reads the file it produced and prints every mesh node's name, translation and
rotation, so the export can be checked against Blender's own N-panel before anything is built.
"""
import json
import math
import struct
import sys

import bpy

WANT = {
    'export_format': 'GLB',
    'use_selection': False,
    'export_yup': True,
    # APPLY MODIFIERS AT EXPORT TIME - never in the .blend (2026-10-19).  The author keeps live
    # geometry-nodes modifiers and curves in the scene and the GAME gets what the author SEES.
    # Blender evaluates them for the export only, and the node transforms survive: measured on the
    # arena, 1499/1499 nodes kept their own translation and 690 their rotation, so this is NOT a
    # BAKED export (a baked one has no transforms at all and level_from_glb.py refuses it without
    # --reference).  The thing that forced it: the 13 `Road Top` objects are CURVES with a geometry
    # nodes modifier, and with this False they arrived as nodes with NO mesh - the road was silently
    # missing from the level while Blender happily showed it.  `--no-apply` restores the old
    # behaviour for an A/B on a specific file.
    'export_apply': True,
    'export_animations': False,
    'export_skins': False,
    'export_morph': False,
    'export_extras': True,
    'export_cameras': False,
    'export_lights': False,
    'export_materials': 'EXPORT',
    'export_texcoords': True,
    'export_normals': True,
    'export_tangents': False,
    'export_draco_mesh_compression_enable': False,
}


def log(m):
    print('[export] %s' % m)


def read_glb(path):
    raw = open(path, 'rb').read()
    total = struct.unpack_from('<I', raw, 8)[0]
    off, js, bin0 = 12, None, b''
    while off < total:
        clen, _ctype = struct.unpack_from('<II', raw, off)
        kind = raw[off + 4:off + 8]
        if kind == b'JSON':
            js = json.loads(raw[off + 8:off + 8 + clen].decode('utf-8'))
        elif kind == b'BIN\x00' and not bin0:
            bin0 = raw[off + 8:off + 8 + clen]
        off += 8 + clen + ((-clen) % 4)
    return js, bin0


def unrealize_geometry_instances():
    """Keep geometry-nodes INSTANCES instead of letting the tree bake them (FINDINGS 9H.79).

    `Mult Curve Instancing` ends with a Realize Instances node, so the curve's planks arrived as one
    3,504-vertex mesh with no identity: every plank lost its `LIB_Plank` model and the level got a
    single blob instead of placements.  Rewiring around that node - the geometry input straight to its
    consumers - makes the instances survive to `realize_instances()`, which turns them into real
    objects sharing the LIB model's data.  Measured on quilt_test: 0 instances before, 30 after
    (3 each of LIB_Plank .. .005, 2 each of .006 .. .011).
    """
    groups = set()
    for obj in bpy.data.objects:
        for m in getattr(obj, 'modifiers', []):
            if m.type == 'NODES' and getattr(m, 'node_group', None) is not None:
                groups.add(m.node_group)
    removed = 0
    for group in groups:
        for node in [n for n in group.nodes if n.bl_idname == 'GeometryNodeRealizeInstances']:
            links = list(group.links)
            src = next((l.from_socket for l in links
                        if l.to_node == node and l.to_socket.name == 'Geometry'), None)
            outs = [(l.to_node, l.to_socket) for l in links if l.from_node == node]
            for l in [l for l in links if l.to_node == node or l.from_node == node]:
                group.links.remove(l)
            if src is not None:
                for to_node, to_socket in outs:
                    group.links.new(src, to_socket)
            group.nodes.remove(node)
            removed += 1
    if removed:
        bpy.context.view_layer.update()
        log('unrealize: %d Realize Instances node(s) rewired around, so geometry-nodes instances '
            'survive and become placements of their own models' % removed)
    return removed


import mathutils  # noqa: E402  (Blender always provides it)


def realize_instances():
    """Make the evaluated OBJECT INSTANCES real, so the exporter writes them (FINDINGS 9H.54).

    A geometry-nodes modifier that scatters a master - the author's `Distribute Everything`, and the two
    bone `LIB_` masters it spreads 34 times on quilt_test - produces INSTANCES, and the glTF exporter
    writes no node for one.  The scene then exports the host and none of the scattered pieces, and the
    build sees the bone masters as orphans (nothing instances them).

    Each instance becomes a real object via `source.copy()`, so it SHARES its source's mesh data - which
    is exactly what the build's instance rule keys on: same mesh data as a `LIB_` master means that
    unit - keeps the source's modifier stack (the Planks instance needs its own), and takes the
    instance's world matrix, which is its placement.  The depsgraph yields wrappers that are only valid
    DURING iteration, so nothing is held past the loop: source and copied matrix are collected first.
    """
    dg = bpy.context.evaluated_depsgraph_get()
    jobs, coll_only = [], 0        # (source object, instance matrix, HOST that instanced it)
    for inst in dg.object_instances:
        if not inst.is_instance:
            continue
        src = getattr(inst, 'instance_object', None)
        if src is None:
            coll_only += 1                      # a COLLECTION instance: counted, not realised
            continue
        host = getattr(inst, 'parent', None) or src
        jobs.append((src, inst.matrix_world.copy(), host))
    if not jobs:
        return 0, coll_only
    coll = bpy.data.collections.get('_instances')
    if coll is None:
        coll = bpy.data.collections.new('_instances')
        bpy.context.scene.collection.children.link(coll)
    # A MIRROR MODIFIER ON A SCATTER HOST CANNOT MIRROR INSTANCES (FINDINGS 9H.80): the modifier only
    # mirrors MESH geometry, so once the Realize Instances node is out of the way the host's mirror has
    # nothing to act on and the mirrored half disappears.  The mirror belongs on each INSTANCE instead -
    # same planes, same frame, applied to every instance's matrix.
    def mirrored_matrices(src, mw):
        out = []
        for m in [x for x in getattr(src, 'modifiers', []) if x.type == 'MIRROR']:
            axes = [i for i, on in enumerate(m.use_axis) if on]
            if not axes:
                continue
            if m.mirror_object is not None:
                loc, rot, _s = m.mirror_object.matrix_world.decompose()
                frame = mathutils.Matrix.Translation(loc) @ rot.to_matrix().to_4x4()
            else:
                frame = None
            for mask in range(1, 1 << len(axes)):
                R = mathutils.Matrix.Identity(4)
                for bit, ax in enumerate(axes):
                    if mask & (1 << bit):
                        R[ax][ax] = -1.0
                W = (frame @ R @ frame.inverted()) if frame is not None else \
                    (src.matrix_world @ R @ src.matrix_world.inverted())
                out.append(W @ mw)
        return out

    made_mirrored = 0
    for src, mw, host in jobs:
        obj = src.copy()                        # shares the DATA and keeps the modifiers
        obj.name = '%s_inst' % src.name
        obj['gauntlet_instance_of'] = src.name  # so it is NOT mistaken for a master (see tag_units)
        if src.type == 'CURVE':
            # A CURVE HOST'S OWN REALISED COPY IS SCAFFOLDING (FINDINGS 9H.73): the curve exists to
            # scatter its instances, so neither it nor a copy of it is part of the level.  The
            # instances it places (the bones, the planks) are copies of their own MESH masters and
            # are left alone.
            obj['gauntlet_instanced'] = True
        obj.parent = None
        obj.matrix_world = mw
        coll.objects.link(obj)
        # THE HOST'S MIRROR, applied to the INSTANCE's matrix: the host is what carries the
        # MIRROR modifier (FINDINGS 9H.80), the instanced LIB model never does.
        for k, mm in enumerate(mirrored_matrices(host, mw)):
            mobj = obj.copy()               # copy() already shares the data: one unit, many placements
            mobj.name = '%s_mirror%d' % (obj.name, k)
            mobj.parent = None
            mobj.matrix_world = mm
            mobj['gauntlet_mirror_of'] = src.name
            coll.objects.link(mobj)
            made_mirrored += 1
    # MARK THE HOSTS **AFTER** THE COPIES EXIST.  Custom properties are copied with the object, so
    # marking first gave every instance `gauntlet_instanced` too and the build skipped all of them -
    # 35 placements (every scattered bone and the plank instance) vanished before the reason was clear.
    for src in {id(h): h for _s, _mw, h in jobs}.values():
        try:
            src['gauntlet_instanced'] = True
        except Exception:
            pass
    if made_mirrored:
        log('instance mirrors: %d extra placement(s) - a MIRROR on a scatter host mirrors each '
            'INSTANCE, not the host (FINDINGS 9H.80)' % made_mirrored)
    return len(jobs), coll_only


def realize_mirrors():
    """A MIRROR modifier is an INSTANCE of the model, not baked geometry (FINDINGS 9H.66).

    The author's hall walls are half-models with a Mirror modifier.  `export_apply` bakes that into a
    SECOND, unique mesh, so the mirrored half is a copy of the model that nothing knows is a copy: the
    dev build makes it a unit of its own and the scene ships the geometry twice.

    Here the modifier is removed from the object and the mirrored half becomes a COPY OBJECT that
    shares the model's data - same mesh, therefore the same unit - with the mirror carried as a
    TRANSFORM: a negative scale on the mirror axis (in the object's own frame, or in the mirror
    object's frame when one is set), which is exactly what a level record's transform can hold.  Both
    copies are tagged `gauntlet_unit` with the source's key so the build keys them on one unit, and the
    mirrored one carries `gauntlet_instance_of` so it is not mistaken for a master.

    Bisect and merge options are not reproduced: the two objects together cover what the modifier
    showed, with the seam visible where the halves meet rather than welded.
    """
    import mathutils

    made, axes_named = 0, {}
    for obj in list(bpy.data.objects):
        # CURVES COUNT (FINDINGS 9H.76).  `Planks` is a CURVE with "Mult Curve Instancing", and
        # restricting this pass to MESH objects meant it never got a mirrored copy at all - the
        # instanced planks were only ever placed on one side of the mirror.
        if obj.type not in ('MESH', 'CURVE', 'SURFACE', 'FONT', 'META') or obj.data is None:
            continue
        if obj.get('gauntlet_instanced'):
            # a scatter HOST is not placed, and its MIRROR was applied to every instance instead
            # (realize_instances), so expanding it here would duplicate the whole side.
            continue
        mods = [m for m in obj.modifiers if m.type == 'MIRROR']
        if not mods:
            continue
        key = obj.get('gauntlet_unit') or obj.name
        for m in mods:
            axes = [i for i, on in enumerate(m.use_axis) if on]
            if not axes:
                continue
            if m.mirror_object is not None:
                loc, rot, _scale = m.mirror_object.matrix_world.decompose()
                frame = mathutils.Matrix.Translation(loc) @ rot.to_matrix().to_4x4()
            else:
                frame = None
            # A MIRROR IN n AXES MAKES 2^n - 1 COPIES, NOT ONE (FINDINGS 9H.72).  The modifier
            # mirrors per axis and then mirrors the RESULT, so `use_axis = (X, Y)` yields the base,
            # the X mirror, the Y mirror and the X-then-Y mirror.  Making only the last one halved the
            # wall: what shipped was one quadrant of four.
            for mask in range(1, 1 << len(axes)):
                mirror = mathutils.Matrix.Identity(4)
                label = []
                for bit, ax in enumerate(axes):
                    if mask & (1 << bit):
                        mirror[ax][ax] = -1.0
                        label.append('xyz'[ax])
                if frame is not None:
                    world = frame @ mirror @ frame.inverted()
                else:
                    world = obj.matrix_world @ mirror @ obj.matrix_world.inverted()
                M = world @ obj.matrix_world
                loc, rot, scl = M.decompose()
                dup = obj.copy()
                dup.data = obj.data                   # SHARES the model: one unit, not two
                # KEEP EVERY OTHER MODIFIER (FINDINGS 9H.76).  `Planks` is NODES -> MIRROR, so a copy
                # that dropped the whole stack had no curve instancing left and the mirror looked
                # half-built.  Only the MIRROR modifiers come off; the mirror itself is the
                # placement's transform.
                for _mm in [x for x in dup.modifiers if x.type == 'MIRROR']:
                    dup.modifiers.remove(_mm)
                dup.name = '%s_mirror_%s' % (obj.name, ''.join(label))
                bpy.context.scene.collection.objects.link(dup)
                dup.parent = None
                # glTF DROPS A NEGATIVE NODE SCALE, so the copy is written with the magnitudes and the
                # SIGNS go in extras: one axis mirrored is a reflection (determinant -1), which no
                # rotation can express, and the level writer puts the sign back on the record's scale.
                dup.matrix_world = mathutils.Matrix.Translation(loc) @ rot.to_matrix().to_4x4() @ \
                    mathutils.Matrix.Diagonal([abs(v) for v in scl] + [1.0])
                dup['gauntlet_scale'] = [float(v) for v in scl]
                dup['gauntlet_mirror'] = '+'.join(label)
                # gauntlet_mirror_of, NOT gauntlet_instance_of: a mirror copy is PLACED, and the
                # builder treats every gauntlet_instance_of TARGET as a scatter template it must not
                # place - which skipped the author's planks themselves (9H.73).
                dup['gauntlet_mirror_of'] = obj.name
                dup['gauntlet_unit'] = key
                made += 1
                axes_named['+'.join(label)] = axes_named.get('+'.join(label), 0) + 1
            obj['gauntlet_unit'] = key
            obj['gauntlet_master'] = True
            obj.modifiers.remove(m)
    if made:
        log('mirrors: %d MIRROR copy(s) from %d object(s), one per axis combination - the X+ and Y+ '
            'quadrants are REFLECTIONS, so their sign is carried in extras (%s)'
            % (made, sum(1 for o in bpy.data.objects if o.get('gauntlet_master')), ', '.join(
                '%s x%d' % kv for kv in sorted(axes_named.items()))))
    return made


def tag_units():
    """Tag each object with the UNIT it belongs to, for the build to read (FINDINGS 9H.54).

    The author's rule: a `LIB_` object is a unit, and anything INSTANCED from it - whatever it is called -
    is that unit.  In Blender the instance relationship IS the shared object data, so it is resolved here
    from the data links and written into `gauntlet_unit` (and `gauntlet_master` on the masters), which
    `export_extras` puts on the glTF node.  Doing it this way rather than by mesh index matters because
    `export_apply` gives every evaluated object a mesh of its own: the shared-data link does not survive
    into the GLB, the tag does.
    """
    master_of = {}
    for o in bpy.data.objects:
        if o.type == 'MESH' and o.data is not None and o.name[:4].upper() == 'LIB_':
            key = o.name[4:].strip() or o.name
            master_of.setdefault(o.data.name, key)
    tagged = 0
    for o in bpy.data.objects:
        if o.type != 'MESH' or o.data is None:
            continue
        key = master_of.get(o.data.name)
        if key is None:
            continue                      # no LIB_ master uses this data: it is its own unit
        o['gauntlet_unit'] = key
        if o.name[:4].upper() == 'LIB_' and not o.get('gauntlet_instance_of') \
                and not o.get('gauntlet_mirror_of'):
            o['gauntlet_master'] = True     # a realised COPY of a master is an instance, not a master
        tagged += 1
    return tagged, len(master_of)


def main():
    argv = sys.argv
    out = argv[argv.index('--') + 1] if '--' in argv else 'export.glb'
    props = {p.identifier for p in bpy.ops.export_scene.gltf.get_rna_type().properties}
    kwargs = {k: v for k, v in WANT.items() if k in props}
    if '--no-apply' in argv and 'export_apply' in kwargs:
        kwargs['export_apply'] = False
        log('--no-apply: modifiers are NOT evaluated for this export - an object that needs them '
            '(a curve, a geometry-nodes modifier) will arrive as a node with no mesh')
    dropped = sorted(set(WANT) - set(kwargs))
    if dropped:
        log('this Blender does not know: %s' % ', '.join(dropped))
    if '--no-unrealize' not in argv:
        unrealize_geometry_instances()
    if '--no-realize' not in argv:
        made, coll_only = realize_instances()
        if made or coll_only:
            log("instances: %d evaluated instance(s) realised as objects - each shares its source's "
                "mesh, so the build sees it as an instance of that unit%s"
                % (made, '' if not coll_only else
                   '; %d COLLECTION instance(s) were NOT realised (report only)' % coll_only))
    if '--no-mirrors' not in argv:
        realize_mirrors()
    tagged, masters = tag_units()
    log('units: %d object(s) tagged with a unit, from %d LIB_ master data block(s)' % (tagged, masters))
    for obj in bpy.data.objects:
        obj.select_set(False)
    log('scene: %d objects, %d with meshes'
        % (len(bpy.data.objects), sum(1 for o in bpy.data.objects if o.type == 'MESH')))
    bpy.ops.export_scene.gltf(filepath=out, **kwargs)
    log('wrote %s' % out)

    js, _bin = read_glb(out)
    log('nodes in the file (name, translation, rotation, scale):')
    for i, node in enumerate(js.get('nodes', [])):
        if 'mesh' not in node:
            log('  %2d %-20s NO MESH' % (i, node.get('name', '')))
            continue
        t = node.get('translation', [0, 0, 0])
        q = node.get('rotation', [0, 0, 0, 1])
        s = node.get('scale', [1, 1, 1])
        # what our converter will store: the axis and angle of this rotation
        w = max(-1.0, min(1.0, q[3]))
        angle = 2.0 * math.degrees(math.acos(abs(w)))
        log('  %2d %-20s t=(%8.4f,%8.4f,%8.4f)  q=(%+.4f,%+.4f,%+.4f,%+.4f)  %7.2f deg'
            % (i, node.get('name', ''), t[0], t[1], t[2], q[0], q[1], q[2], q[3], angle))
        if any(abs(v - 1.0) > 1e-6 for v in s):
            log('      scale = %s' % [round(v, 4) for v in s])

    # WHAT ARRIVED WITHOUT GEOMETRY.  A node with no mesh cannot become a unit or be placed, so an
    # object that SHOULD have geometry and did not is the one failure this export can hide - it is
    # exactly how the 13 Road Top curves went missing (their modifiers were not applied).  Empties
    # and other markers are expected to have no mesh, so only objects that could have one are
    # reported.
    by_name = {o.name: o for o in bpy.data.objects}
    hollow = []
    for node in js.get('nodes', []):
        if 'mesh' in node:
            continue
        o = by_name.get(node.get('name', ''))
        if o is not None and o.type in ('MESH', 'CURVE', 'SURFACE', 'META', 'FONT'):
            hollow.append((node.get('name', ''), o.type))
    if hollow:
        log('')
        log('WARNING: %d object(s) that should have geometry arrived with NO mesh:' % len(hollow))
        for name, kind in hollow[:20]:
            log('    %-24s (a Blender %s object)' % (name, kind.lower()))
        if len(hollow) > 20:
            log('    ... and %d more' % (len(hollow) - 20))
        log('  They cannot be built into units or placed in the level.  A curve or an object with')
        log('  modifiers needs export_apply (the default); a mesh with no polygons or a hidden')
        log('  object needs fixing in Blender.')


main()
