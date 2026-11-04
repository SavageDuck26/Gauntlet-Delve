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

# THE CANONICAL REFLECTION, expressed in the MODEL's own space.  Every reflection of a model differs
# only by a rotation, so baking THIS one into the variant's mesh and letting the placement carry the
# leftover rotation gives every reflected copy of that model the SAME mesh - which is what makes a
# mirrored model cost one unit instead of one unit per placement.  It is self-inverse.
REFLECT_X = mathutils.Matrix.Diagonal((-1.0, 1.0, 1.0, 1.0))


def realize_multi_array_hosts():
    """Complete a STACKED array instead of collapsing it onto the first modifier (2026-11-04).

    `unrealize_geometry_instances` removes the Realize Instances node so the depsgraph exposes
    instances.  That is right for a SINGLE array (the wall rows) and for curve scattering, but a
    host with TWO array modifiers exposes only the FIRST array's matrices: the second array's
    copies land on the same positions.  Measured on `caverock_floor_4c_4c.001`: the evaluated
    stack is 14 tiles, but the depsgraph handed back 16 instances at only 8 positions, so the
    level drew the first array twice and the second array nowhere.

    Evaluate the FULL stack instead (Realize still intact at this point), split the resulting mesh
    into connected components, and make one placement of the host's own mesh per component.  Each
    copy shares the host's mesh data, so the build sees them as instances of that unit, and the
    host itself is removed so its baked mesh is not exported as one giant node.

    Translation-only arrays are handled.  A component whose extents do not match the base mesh is a
    rotated/scaled array; it is logged and the host is left for the old instance pass rather than
    emitting a wrong transform.
    """
    import bmesh
    import collections

    def _bbox(points):
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        zs = [p[2] for p in points]
        return (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))

    def _close(a, b, tol=1e-3):
        return all(abs(x - y) <= tol for x, y in zip(a, b))

    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    coll = bpy.data.collections.get('_instances')
    if coll is None:
        coll = bpy.data.collections.new('_instances')
        bpy.context.scene.collection.children.link(coll)

    made = 0
    for obj in list(bpy.data.objects):
        if obj.type != 'MESH' or obj.data is None:
            continue
        arrays = [m for m in obj.modifiers
                  if m.type == 'NODES' and getattr(m, 'node_group', None) is not None
                  and any(n.bl_idname == 'GeometryNodeInstanceOnPoints'
                          for n in m.node_group.nodes)]
        if len(arrays) < 2:
            continue
        if any(m.type == 'MIRROR' for m in obj.modifiers):
            log('multi-array %s: SKIPPED (MIRROR present; a stacked array and a mirror cannot be '
                'composed here yet)' % obj.name)
            continue

        eo = obj.evaluated_get(dg)
        me = eo.to_mesh()
        if me is None or not me.polygons:
            eo.to_mesh_clear()
            continue
        bm = bmesh.new()
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        parent = list(range(len(bm.faces)))

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for edge in bm.edges:
            faces = [f.index for f in edge.link_faces]
            for i in range(1, len(faces)):
                union(faces[0], faces[i])
        comps = collections.defaultdict(list)
        for face in bm.faces:
            comps[find(face.index)].append(face)

        base = obj.data
        base_c = sum((mathutils.Vector(v.co) for v in base.vertices), mathutils.Vector())
        base_c /= max(1, len(base.vertices))
        base_ext = _bbox([tuple(v.co) for v in base.vertices])
        host_mw = obj.matrix_world.copy()
        host_unit = obj.get('gauntlet_unit') or obj.name
        index, skipped = 0, False
        for faces in comps.values():
            verts = [mathutils.Vector(v.co) for f in faces for v in f.verts]
            if not verts:
                continue
            center = sum(verts, mathutils.Vector()) / len(verts)
            ext = _bbox([tuple(v) for v in verts])
            if not _close(ext, base_ext):
                log('multi-array %s: component extent %s != base %s - skipped (a rotated/scaled '
                    'array is not handled here)' % (obj.name, ext, base_ext))
                skipped = True
                break
            dup = obj.copy()                        # shares the DATA and copies custom props
            dup.data = obj.data
            for mod in list(dup.modifiers):
                dup.modifiers.remove(mod)
            dup.parent = None
            dup.matrix_world = host_mw @ mathutils.Matrix.Translation(center - base_c)
            dup.name = '%s_inst' % obj.name if index == 0 else '%s_inst.%03d' % (obj.name, index)
            dup['gauntlet_instance_of'] = obj.name
            dup['gauntlet_unit'] = host_unit
            dup['gauntlet_instance_content'] = True
            if dup.get('gauntlet_master') is not None:
                del dup['gauntlet_master']
            coll.objects.link(dup)
            made += 1
            index += 1
        eo.to_mesh_clear()
        bm.free()
        if not skipped:
            # The host's baked mesh would otherwise export as ONE 14-tile node and the level
            # would place that whole floor at one transform.
            bpy.data.objects.remove(obj, do_unlink=True)
    if made:
        log('multi-array hosts: %d placement(s) from connected components - the FULL stack is '
            'emitted, not just the first array modifier' % made)
    return made


def baked_reflection(obj, local_matrix, at_world):
    """A copy of `obj` whose MESH carries the reflection, so its transform stays positive.

    WHY THIS EXISTS.  A mirror was carried as a NEGATIVE OBJECT SCALE, which is what a level record's
    transform can hold and which puts the geometry in exactly the right place - but a reflection has
    determinant -1, so it also REVERSES TRIANGLE WINDING.  This renderer does not compensate for a
    negative scale, so the mirrored side's front faces become back faces and are culled: the author's
    report was "mirrored objects aren't keeping the correct normals, some faces are culling", with the
    geometry itself correctly placed.

    Baking the reflection into a private mesh and flipping the normals puts the winding back where the
    shader expects it, and the placement keeps an ordinary positive scale - so nothing downstream has to
    know a reflection ever happened.  The mesh is a COPY, so the mirrored half becomes its own unit; that
    is the cost of correct orientation, and it is the only way to have both halves face outward while
    each is placed with a positive transform.

    `local_matrix` is the reflection expressed in the object's own frame; `at_world` is the transform the
    copy is left with, so callers pick where the result ends up without touching the mesh again.

    Returns None when the object has no mesh of its own.  A CURVE host (`Planks`, whose geometry-nodes
    modifier instances the planks) cannot be baked or winding-flipped here, and it does not need to be:
    it is never placed, and its mirror is applied to each INSTANCE by realize_instances().  Callers fall
    back to the old negative-scale carry for those.
    """
    if obj.type != 'MESH' or not isinstance(obj.data, bpy.types.Mesh):
        return None
    dup = obj.copy()
    dup.data = obj.data.copy()              # private mesh: the reflected one
    dup.data.transform(local_matrix)
    if local_matrix.determinant() < 0.0:
        # a reflection reverses the winding of every triangle: put the faces back outward
        try:
            dup.data.flip_normals()
        except Exception:
            import bmesh
            bm = bmesh.new()
            bm.from_mesh(dup.data)
            bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
            bm.to_mesh(dup.data)
            bm.free()
    dup.parent = None
    dup.matrix_world = at_world
    return dup



def bake_curve_hosts(patterns):
    """Turn matching CURVE hosts into MESH objects before the glTF export.

    The glTF exporter writes no node for a CURVE object, even with export_apply, so a geometry-nodes
    curve whose evaluated result is a real mesh (quilt_test `Chains Middle`: 6,720 verts) arrives as
    a warning and the chain is missing.  Baking the EVALUATED mesh preserves what Blender shows,
    including the curve's mirror and its realised geometry-nodes instances.  The original curve is
    removed only from this in-memory export, never from the .blend.

    `patterns` are name substrings; the build config sends `Chain`, so the plank curves keep their
    per-instance realisation and the chains become complete mesh units.
    """
    if not patterns:
        return 0
    dg = bpy.context.evaluated_depsgraph_get()
    made = 0
    for obj in list(bpy.data.objects):
        if obj.type != 'CURVE':
            continue
        if not any(p.lower() in obj.name.lower() for p in patterns):
            continue
        eo = obj.evaluated_get(dg)
        try:
            mesh = bpy.data.meshes.new_from_object(eo, depsgraph=dg)
        except Exception:
            try:
                tmp = eo.to_mesh()
                mesh = tmp.copy()
                eo.to_mesh_clear()
            except Exception:
                continue
        if mesh is None or not len(mesh.vertices) or not len(mesh.polygons):
            if mesh is not None:
                bpy.data.meshes.remove(mesh)
            continue
        if not mesh.materials and obj.data is not None:
            for mat in obj.data.materials:
                if mat is not None:
                    mesh.materials.append(mat)
        new = bpy.data.objects.new(obj.name + '_baked', mesh)
        new.matrix_world = obj.matrix_world.copy()
        for coll in obj.users_collection:
            coll.objects.link(new)
        name = obj.name
        bpy.data.objects.remove(obj, do_unlink=True)
        new.name = name
        made += 1
    if made:
        bpy.context.view_layer.update()
    return made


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
        # AN ARRAY/GN HOST'S COPY MUST BE A LEAF PLACEMENT.  The wall objects use a
        # geometry-nodes `Array` modifier whose output is instances.  unrealize_geometry_instances
        # turns those into depsgraph instances, so this loop creates the array elements as copies of
        # the HOST; but keeping the host's instance-producing modifier makes each copy emit
        # instances-only too, and the glTF exporter writes it with NO MESH.  Remove just that
        # modifier from the COPY (never from the .blend), leaving its source mesh as the placement.
        # A host that scatters a DIFFERENT source has src is not host, so that source's own
        # modifiers are left alone (e.g. the plank instances).
        stripped = 0
        if src is host and src.type == 'MESH':
            for m in list(obj.modifiers):
                if (m.type == 'NODES' and m.node_group is not None
                        and any(n.bl_idname == 'GeometryNodeInstanceOnPoints'
                                for n in m.node_group.nodes)):
                    obj.modifiers.remove(m)
                    stripped += 1
        if stripped:
            # This copy is a REAL PLACEMENT of the host's own mesh (the Array elements),
            # not a duplicate of a curve host.  The level must keep it; the curve-host
            # copies have no mesh and remain skipped by the old rule.
            obj['gauntlet_instance_content'] = True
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
            # BAKE THE REFLECTION (see baked_reflection).  Carrying it as a negative scale placed the
            # geometry correctly but reversed the winding, and this renderer does not compensate, so the
            # mirrored instances had their front faces culled.  local = mw^-1 @ mm expresses the
            # reflection in the instance's own frame; the copy stays at the UNREFLECTED matrix so the
            # resulting world transform is exactly mm.
            # A = mm @ REFLECT_X  =>  A @ REFLECT_X = mm, so the variant's canonically-reflected mesh
            # lands exactly on mm, and det(A) = +1 keeps the placement's scale positive.  ONE VARIANT
            # PER MODEL: REFLECT_X is identical for every instance of `src`, so they all bake the same
            # mesh and share one unit key - keying per instance created 31 extra units
            # (plank_001_inst_001_mirror0.unit, ... measured).
            mobj = baked_reflection(obj, REFLECT_X, mm @ REFLECT_X)
            if mobj is None:
                # an instanced CURVE/etc: cannot be baked; keep the old negative-scale carry
                mobj = obj.copy()
                mobj.data = obj.data
                mobj.parent = None
                mobj.matrix_world = mm
            else:
                base = src.name[4:].strip() if src.name[:4].upper() == 'LIB_' else src.name
                mobj['gauntlet_unit'] = '%s_mirror' % base
            mobj.name = '%s_mirror' % obj.name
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
            # ONE REFLECTED VARIANT PER MODEL.  Every reflection of a model differs from REFLECT_X only
            # by a rotation, so the canonical reflection is baked once into the variant's mesh and each
            # reflection case places that same mesh with the leftover rotation - one extra unit per
            # mirrored model, not one per placement (keying per object produced 40 units).
            variant_key = '%s_mirror' % (obj.name[4:].strip()
                                         if obj.name[:4].upper() == 'LIB_' else obj.name)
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
                if M.determinant() > 0.0:
                    # TWO REFLECTIONS COMPOSE TO A ROTATION.  For `use_axis=(X,Y)` the third copy (X+Y)
                    # is a 180 deg rotation with determinant +1, so the source mesh already winds
                    # correctly under it: place the ORIGINAL unit and create no variant at all.  This is
                    # exactly the author's report - the xy mirror rendered fine while x and y culled.
                    dup = obj.copy()
                    dup.data = obj.data
                    dup.parent = None
                    dup.matrix_world = M
                    dup['gauntlet_unit'] = key
                else:
                    # A TRUE REFLECTION.  A = M @ REFLECT_X  =>  the variant's canonically-reflected
                    # mesh lands exactly on M, and det(A) = +1 keeps the record's scale POSITIVE - the
                    # negative sign that reversed the winding is gone.
                    dup = baked_reflection(obj, REFLECT_X, M @ REFLECT_X)
                    if dup is None:
                        # a CURVE host cannot be baked; it is never placed and realize_instances()
                        # mirrors each of its instances instead, so there is nothing to add here.
                        continue
                    dup['gauntlet_unit'] = variant_key
                # KEEP EVERY OTHER MODIFIER (FINDINGS 9H.76).  `Planks` is NODES -> MIRROR, so a copy
                # that dropped the whole stack had no curve instancing left and the mirror looked
                # half-built.  Only the MIRROR modifiers come off; the reflection is in the mesh now.
                for _mm in [x for x in dup.modifiers if x.type == 'MIRROR']:
                    dup.modifiers.remove(_mm)
                # STRIP THE LIB_ PREFIX: a baked variant has its own mesh, so it is NOT a master and
                # must not be counted as one (leaving the prefix took tag_units from 37 to 67 masters).
                base = obj.name[4:].strip() if obj.name[:4].upper() == 'LIB_' else obj.name
                dup.name = '%s_mirror_%s' % (base, ''.join(label))
                bpy.context.scene.collection.objects.link(dup)
                # gauntlet_mirror_of, NOT gauntlet_instance_of: a mirror copy is PLACED, and the
                # builder treats every gauntlet_instance_of TARGET as a scatter template it must not
                # place - which skipped the author's planks themselves (9H.73).
                dup['gauntlet_mirror'] = '+'.join(label)
                dup['gauntlet_mirror_of'] = obj.name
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

    def lib_own_key(name):
        """The unit key of a LIB_-named object: LIB_ off, `_inst` copies collapsed onto their model.

        THE AUTHOR'S RULE (2026-11-01): a `LIB_` object is ALWAYS its own unit, so Blender's numeric
        suffixes must NOT be stripped here.  `LIB_Plank`, `LIB_Plank.001` ... `LIB_Plank.011` are twelve
        different models - and base_name(), whose job is to merge `Floor` with `LIB_Floor`, merges them
        too and hands all twelve the FIRST master's mesh.  Measured: plank_001..004 all shipped the same
        124-vertex mesh while the GLB held 124/226/159/224/226/163/117/165.

        `_inst` is the export's own suffix for a realised instance copy (realize_instances) and for a
        baked mirror (realize_mirrors names them `<model>_mirror_<axes>`; a mirror is its own unit and
        keeps its own name), so an instance collapses back onto its model while a mirror stays distinct.
        """
        n = name[4:].strip() if name[:4].upper() == 'LIB_' else name
        # A REFLECTED COPY COLLAPSES TO `<model>_mirror`, whichever path made it: an instance mirror is
        # `LIB_Plank.001_inst.001_mirror` and an object mirror is `LIB_Plank.001_mirror_x`.  They bake the
        # SAME canonical REFLECT_X mesh, so one variant per model is correct and they must share the key.
        mirrored = '_mirror' in n
        if '_inst' in n:
            n = n.split('_inst', 1)[0]
        if mirrored:
            n = n.split('_mirror', 1)[0].rstrip('_') + '_mirror'
        return n.strip() or name

    for o in bpy.data.objects:
        if o.type != 'MESH' or o.data is None:
            continue
        if o.name.startswith('NAV_'):
            # NAV_ meshes are collision proxies consumed by blender_nav_map.py, not visual units.
            o['gauntlet_nav'] = True
            continue
        if o.name[:4].upper() == 'LIB_':
            # EVERY LIB_ OBJECT IS ITS OWN UNIT, whether or not it shares mesh data with another one.
            key = lib_own_key(o.name)
        else:
            key = master_of.get(o.data.name)
            if key is None:
                continue                  # no LIB_ master uses this data: it is its own unit
        o['gauntlet_unit'] = key
        if o.name[:4].upper() == 'LIB_' and not o.get('gauntlet_instance_of') \
                and not o.get('gauntlet_mirror_of') and '_inst' not in o.name:
            o['gauntlet_master'] = True     # a realised COPY of a master is an instance, not a master
        tagged += 1
    return tagged, len(master_of)


def main():
    argv = sys.argv
    out = argv[argv.index('--') + 1] if '--' in argv else 'export.glb'
    bake_patterns = []
    for i, arg in enumerate(argv):
        if arg == '--bake-curves' and i + 1 < len(argv):
            bake_patterns += [p.strip() for p in argv[i + 1].split(',') if p.strip()]
        elif arg.startswith('--bake-curves='):
            bake_patterns += [p.strip() for p in arg.split('=', 1)[1].split(',') if p.strip()]
    props = {p.identifier for p in bpy.ops.export_scene.gltf.get_rna_type().properties}
    kwargs = {k: v for k, v in WANT.items() if k in props}
    if '--no-apply' in argv and 'export_apply' in kwargs:
        kwargs['export_apply'] = False
        log('--no-apply: modifiers are NOT evaluated for this export - an object that needs them '
            '(a curve, a geometry-nodes modifier) will arrive as a node with no mesh')
    dropped = sorted(set(WANT) - set(kwargs))
    if dropped:
        log('this Blender does not know: %s' % ', '.join(dropped))
    if bake_patterns:
        baked = bake_curve_hosts(bake_patterns)
        if baked:
            log('baked %d curve host(s) to mesh (%s) - the glTF exporter cannot write curve geometry'
                % (baked, ', '.join(bake_patterns)))
    # STACKED ARRAYS FIRST: this needs the Realize Instances nodes intact, because it evaluates the
    # full modifier stack and splits the result into placements.  Doing it after the unrealize pass
    # is what collapsed the second array onto the first (2026-11-04).
    if '--no-multi-array' not in argv:
        realize_multi_array_hosts()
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


if __name__ == '__main__':
    main()
