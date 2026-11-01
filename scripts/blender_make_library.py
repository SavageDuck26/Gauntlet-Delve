#!/usr/bin/env python3
"""Build ONE viewable .blend from the shipped game: every unit as an object, every material with its
diffuse texture, ready to browse (FINDINGS 9H.53).

Run it through Blender:

    blender --background --python blender_make_library.py -- \
        --dump ~/Documents/Coding/Gauntlet-Export --out ~/Documents/Gauntlet-Library.blend

WHAT IT MAKES

  * every `unit` resource that has a converted GLB becomes an OBJECT, named by its resource path and
    filed in a collection named after its first path segment (characters, blocks, props, gameobjects,
    equipment, effects, ...).  Level and quilt resources are excluded: a level is a placement list,
    not a shape, and the quilts ARE level files (their names are `<env>_quilt_<shape>__<sides>__<v>`,
    17.16), so excluding `level` excludes both.
  * every `material` resource becomes a Blender material, named exactly as the resource, with its
    DIFFUSE texture on a Principled BSDF so it reads correctly in material preview.  Unused ones are
    kept (fake user) so the whole catalogue is browsable.
  * every unit's mesh slots are bound to those materials, so a prop looks like itself.

WHY THE JOIN IS A CONVENTION, AND WHY THAT IS SAFE HERE.  A unit's mesh block names its material
(`m_cryptsmooth_floor_01`), the material resources carry their own paths, and the textures are named
by what they are for: `<family>_diff`, `_norm`, `_illum`, `_dark_diff`.  So a diffuse is found by
matching the material name against the texture names - exact first, then the same basename with a
diffuse suffix, then the same directory.  Every choice is recorded as a custom property
(`gauntlet_diffuse`) on the material and in the report, so an approximate match is visible rather than
silent.  (The material BODY also stores texture ids, but they are per-package indices - they matched
neither the manifest's name hashes nor the hash database, in either byte order - and decoding them is
a job of its own; this gets the library built and readable now.)

THE FRAME.  The dump's GLBs carry the ENGINE's vertices (Z-up) inside a Y-up file, so Blender's
importer tips them onto their side.  Each imported object is therefore rotated -90 about X and the
transform is APPLIED, which leaves clean Z-up geometry in the file.
"""
from __future__ import annotations

import argparse
import csv
import math
import re
import sys
import time
from pathlib import Path

import bpy

DIFFUSE_SUFFIXES = ('_diff', '_det', '_diffuse', '_d', '_color', '_albedo', '_dark_diff', '_col')
SKIP_TYPES = {'level'}                      # a level is a placement list; quilts are level files


def log(msg):
    print(msg, flush=True)


def parse_args():
    argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument('--dump', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--manifest', default=None,
                    help='default: <repo>/Data/bundle_manifest/04_bundle_resources.csv')
    ap.add_argument('--limit', type=int, default=0, help='import only the first N units (smoke test)')
    ap.add_argument('--filter', default=None, help='only unit paths containing this substring')
    ap.add_argument('--pack', action='store_true', help='pack the images INTO the .blend')
    ap.add_argument('--report', default=None, help='default: <out>.report.txt')
    ap.add_argument('--strict-textures', action='store_true',
                    help='skip an object if ANY of its material slots lacks a texture (default: only '
                         'when NONE of them has one - a prop with one textured and one plain slot is '
                         'still worth looking at)')
    ap.add_argument('--no-layout', action='store_true',
                    help='do not spread the objects out; leave them where the game has them')
    ap.add_argument('--gap', type=float, default=2.0, metavar='UNITS',
                    help='clear space left between objects when they are spread out (default 2)')
    ap.add_argument('--layout-width', type=float, default=0.0, metavar='UNITS',
                    help='width of the shelf rows when spreading out; default: about the square root '
                         'of the total area, so the layout stays roughly square')
    ap.add_argument('--slice', default=None, metavar='K:N',
                    help='import only the units where index %% N == K.  This is what makes the build '
                         'PARALLEL: run N of these at once (scripts/build_library_parallel.py does), '
                         'then merge them with --append.  The material catalogue is built in every '
                         'slice - it costs ~5s and Blender de-duplicates it on append.')
    ap.add_argument('--append', action='append', default=None, metavar='FILE',
                    help='skip the import and instead APPEND every object, material, image and '
                         'collection from this .blend (repeatable).  Used by the merge step: the '
                         'slices are appended into one library.')
    return ap.parse_args(argv)


def read_manifest(path: Path):
    """[(type, name, size)] for every shipped resource, level files dropped."""
    rows = []
    with open(path, newline='') as f:
        for r in csv.DictReader(f):
            if r['type'] in SKIP_TYPES:
                continue
            rows.append((r['type'], r['name'] or r['name_hash'], int(r['body_size'] or 0)))
    return rows


def build_indexes(dump: Path):
    """What the dump holds, by resource name: unit GLBs, texture images, material bodies.

    The extension is stripped EXACTLY (not with `with_suffix`) because resource names legitimately
    contain dots - `with_suffix('')` eats the last component of such a name and folds two resources
    onto one key, which silently lost 682 of the 1,765 unit GLBs the first time this ran.
    """
    units, materials, textures = {}, {}, {}
    for sub, table in (('glb', units), ('png', textures), ('dds', textures)):
        for root in (dump / 'view' / sub / 'named', dump / 'view' / sub / '_unresolved'):
            if not root.exists():
                continue
            for p in root.rglob('*.' + sub):
                rel = p.relative_to(root).as_posix()
                table.setdefault(rel[:-(len(sub) + 1)], p)
    for root in (dump / 'named', dump / 'unresolved'):
        if not root.exists():
            continue
        for p in root.rglob('*.material'):
            rel = p.relative_to(root).as_posix()
            materials.setdefault(rel[:-(len('material') + 1)], p)
    return units, materials, textures


def dir_of(name: str) -> str:
    return name.rsplit('/', 1)[0] if '/' in name else ''


def base_of(name: str) -> str:
    return name.rsplit('/', 1)[-1]


def norm_stem(stem: str) -> str:
    """`m_cryptsmooth_floor_01` -> `cryptsmooth_floor_01` (the mesh-block prefix is not part of it)."""
    return stem[2:] if stem.startswith('m_') and len(stem) > 2 else stem


def find_diffuse(names, textures: dict):
    """The diffuse texture for a material, trying several name families, with the evidence.

    `names` are candidates in priority order: the material resource's own path first, then the unit
    the material belongs to (a unit's material resource usually carries the unit's name - 848 of the
    1828 units do).  Returns (texture_name or None, how).
    """
    for material_name in names:
        if not material_name:
            continue
        stem = norm_stem(base_of(material_name))
        d = dir_of(material_name)
        tries = []
        for suf in DIFFUSE_SUFFIXES:
            tries.append(('%s/%s%s' % (d, stem, suf) if d else '%s%s' % (stem, suf),
                          'same folder, %s' % suf))
        for suf in DIFFUSE_SUFFIXES:
            tries.append(('%s/%s%s' % (d, base_of(material_name), suf) if d
                          else '%s%s' % (base_of(material_name), suf), 'raw name, %s' % suf))
        for cand, how in tries:
            if cand in textures:
                return cand, how
        # WALK UP THE FOLDERS.  A material is named for its place in the tree and the textures usually
        # live beside it or a level or two ABOVE it (`blocks/d01_crypt/floors/x` -> look in
        # blocks/d01_crypt/floors, blocks/d01_crypt, blocks, /), which is where the unit materials'
        # diffuses actually are (`blocks/d01_crypt/cryptsmooth_floor_01_diff` for a floor tile).
        parts = d.split('/') if d else []
        for i in range(len(parts), -1, -1):
            up = '/'.join(parts[:i])
            for suf in DIFFUSE_SUFFIXES:
                cand = ('%s/%s%s' % (up, stem, suf)) if up else ('%s%s' % (stem, suf))
                if cand in textures:
                    return cand, 'walked up to %s, %s' % (up or '/', suf)
            pool = [t for t in textures
                    if dir_of(t) == up and any(s in base_of(t) for s in DIFFUSE_SUFFIXES)]
            starts = [t for t in pool if base_of(t).startswith(stem)]
            if len(starts) == 1:
                return starts[0], 'walked up to %s, name prefix' % (up or '/')
            if i and len(pool) == 1:
                return pool[0], 'walked up to %s, the only diffuse there' % (up or '/')
        for suf in DIFFUSE_SUFFIXES:
            for t in textures:
                if base_of(t) == stem + suf:
                    return t, 'same basename, %s (in %s)' % (suf, dir_of(t) or '/')
        if d:
            same = [t for t in textures
                    if dir_of(t) == d and any(s in base_of(t) for s in DIFFUSE_SUFFIXES)]
            if len(same) == 1:
                return same[0], 'only diffuse-looking texture in %s' % d
    return None, None


def make_image(path: Path, images: dict, pack: bool):
    key = str(path)
    if key in images:
        return images[key]
    try:
        img = bpy.data.images.load(key, check_existing=True)
    except Exception as exc:                       # a dds Blender cannot read, say
        log('   image load failed: %s (%s)' % (path.name, exc))
        images[key] = None
        return None
    if pack:
        try:
            img.pack()
        except Exception as exc:
            log('   image pack failed: %s (%s)' % (path.name, exc))
    images[key] = img
    return img


def make_material(name: str, textures: dict, images: dict, pack: bool, report: list,
                  hints=(), require_texture: bool = False):
    """One Blender material for one material RESOURCE, its diffuse attached when one is found.

    With `require_texture` (the catalogue pass) a material that has no diffuse is NOT created: the
    author's rule (2026-10-29) is that anything missing a texture is logged by name and skipped, so the
    library holds things that can be looked at.  The slot path calls this without it, because a mesh
    whose other slots ARE textured still needs something to render that one.
    """
    existing = bpy.data.materials.get(name)
    if existing is not None and existing.get('gauntlet_built'):
        return existing
    tex, how = find_diffuse([name] + list(hints), textures)
    img = make_image(textures[tex], images, pack) if tex else None
    if img is None and require_texture:
        report.append('MISSING TEXTURE  %-58s %s' % (
            name, 'texture %s has no image in the dump' % tex if tex else 'no texture matches'))
        return None
    mat = existing if existing is not None else bpy.data.materials.new(name)
    mat.use_fake_user = True                  # the whole catalogue survives a save
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputMaterial')
    out.location = (320, 0)
    bsdf = nt.nodes.new('ShaderNodeBsdfPrincipled')
    bsdf.location = (0, 0)
    nt.links.new(bsdf.outputs['BSDF'], out.inputs['Surface'])
    mat['gauntlet_built'] = True
    if img is not None:
        node = nt.nodes.new('ShaderNodeTexImage')
        node.image = img
        node.location = (-340, 0)
        nt.links.new(node.outputs['Color'], bsdf.inputs['Base Color'])
        mat['gauntlet_diffuse'] = tex
        mat['gauntlet_diffuse_match'] = how
    else:
        bsdf.inputs['Base Color'].default_value = (0.55, 0.55, 0.58, 1.0)
        mat['gauntlet_diffuse'] = ''
        mat['gauntlet_diffuse_match'] = 'NONE' if not tex else 'image missing on disk'
        report.append('NO DIFFUSE  %s' % name)
    return mat


def resolve_slot(slot_name: str, unit_name: str, mat_by_name: dict, mat_by_base: dict,
                 textures, images, pack, report):
    """The library material for one of a unit's mesh slot names.

    A mesh block's material name is `m_<something>`; the material RESOURCE for it may be named after
    the unit, after `<something>`, or not exist as a material at all.  All three are handled, and a
    material is created when nothing matches, so no unit is left wearing an imported stub.
    """
    if not slot_name:
        return None
    # BLENDER'S DUPLICATE SUFFIX.  The importer creates a stub per material NAME in each GLB, and once
    # a name is taken the next one arrives as `m_crypt_floor_01.002` - resolving THAT name misses the
    # diffuse and leaves the unit wearing an unbound stub, which is exactly what the first build did.
    # The three-digit tail is Blender's, never the game's, so it is stripped before anything else.
    slot_name = re.sub(r'\.\d{3}$', '', slot_name)
    have = bpy.data.materials.get(slot_name)
    if have is not None and have.get('gauntlet_built'):
        return have
    stem = norm_stem(slot_name)
    d = dir_of(unit_name)
    for cand in (slot_name,
                 '%s/%s' % (d, stem) if d else stem,
                 '%s/%s' % (d, slot_name) if d else slot_name):
        if cand in mat_by_name or cand in bpy.data.materials:
            return make_material(cand, textures, images, pack, report, hints=(unit_name,))
    for base in (slot_name, stem):
        if base in mat_by_base:
            return make_material(mat_by_base[base], textures, images, pack, report,
                                 hints=(unit_name,))
    report.append('NO MATERIAL %s  (slot %s - made from the unit name)' % (unit_name, slot_name))
    return make_material(slot_name, textures, images, pack, report, hints=(unit_name, stem))


def collection_for(name: str, made: dict):
    """One collection per first path segment, so the library browses like the game's own tree."""
    top = name.split('/')[0] or 'misc'
    coll = made.get(top)
    if coll is None:
        coll = bpy.data.collections.get(top)
        if coll is None:
            coll = bpy.data.collections.new(top)
            bpy.context.scene.collection.children.link(coll)
        made[top] = coll
    return coll


def import_unit(glb: Path, name: str, coll, textures, images, pack, report,
                mat_by_name: dict, mat_by_base: dict, strict: bool = False):
    """Import one unit GLB, stand it up, file it, bind its materials.  Returns how many came in.

    An object that has no textured material is SKIPPED and logged with the name of what is missing
    (the author's rule, 2026-10-29): the library is for looking at things.  `strict` also skips an
    object that has SOME textures but not all.
    """
    from mathutils import Matrix
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb))
    new = [o for o in bpy.data.objects if o not in before]
    R = Matrix.Rotation(math.radians(-90.0), 4, 'X')     # engine Z-up data inside a Y-up file
    short = name.split('/')[-1]
    keep, doomed = [], []
    for i, o in enumerate(new):
        if o.type != 'MESH':
            doomed.append(o)
            continue
        world = o.matrix_world.copy()
        o.parent = None
        o.matrix_world = Matrix.Identity(4)
        o.data.transform(R @ world)                      # baked: clean world-space geometry
        for slot in o.material_slots:
            src = slot.material.name if slot.material else ''
            slot.material = resolve_slot(src, name, mat_by_name, mat_by_base, textures,
                                         images, pack, report)
        o.name = short if not keep else '%s_part%d' % (short, i)
        o['gauntlet_unit'] = name               # the layout keeps a unit's parts together by this
        slots = list(o.material_slots)
        missing = [(s.material.name if s.material else '(no material)') for s in slots
                   if not (s.material and s.material.get('gauntlet_diffuse'))]
        textured = any(s.material and s.material.get('gauntlet_diffuse') for s in slots)
        if (not textured) or (strict and missing):
            report.append('SKIP NO TEXTURE  %-34s (unit %s) missing: %s'
                          % (short, name, ', '.join(missing) or '(no material slots)'))
            doomed.append(o)                    # removed AFTER the loop: dropping an object mid-loop
            continue                            # invalidates the references the loop still holds
        keep.append(o)
    for o in doomed:                            # the second pass, where every reference is live
        bpy.data.objects.remove(o, do_unlink=True)
    for o in keep:
        coll.objects.link(o)
        for c in list(o.users_collection):
            if c is not coll:
                c.objects.unlink(o)
    return len(keep)


def world_bounds(o):
    """An object's world AABB - from the MESH's vertices and the object's own transform.

    `bound_box` and `matrix_world` are both computed by a depsgraph evaluation, and in a headless
    session they can be STALE: a merged layout that looked correct in its log produced 28,920
    overlapping pairs, and the checker could not see the spacing either, because both were reading
    bounds at the origin.  The builder bakes every transform into the mesh, so the mesh's own bounds
    transformed by location/rotation/scale IS the world AABB - and none of it needs evaluating.
    """
    from mathutils import Matrix
    verts = o.data.vertices if o.type == 'MESH' else None
    if not verts:
        loc = o.location
        return [loc[i] for i in range(3)], [loc[i] for i in range(3)]
    M = (Matrix.Translation(o.location)
         @ o.rotation_euler.to_matrix().to_4x4()
         @ Matrix.Diagonal(tuple(o.scale) + (1.0,)))
    pts = [M @ v.co for v in verts]
    return ([min(p[i] for p in pts) for i in range(3)],
            [max(p[i] for p in pts) for i in range(3)])


def unit_groups():
    """{unit: [lo, hi, objects]} - a unit's MESH PARTS are laid out TOGETHER: they are one prop."""
    groups = {}
    for o in bpy.data.objects:
        if o.type != 'MESH':
            continue
        key = o.get('gauntlet_unit') or re.sub(r'_part\d+$', '', o.name)
        lo, hi = world_bounds(o)
        g = groups.setdefault(key, [[1e18] * 3, [-1e18] * 3, []])
        for k in range(3):
            g[0][k] = min(g[0][k], lo[k])
            g[1][k] = max(g[1][k], hi[k])
        g[2].append(o)
    return groups


def spread_out(gap: float, width: float):
    """Lay every unit out on shelves so no two BOUNDING BOXES overlap.

    Each unit is translated so that its AABB starts at the current shelf position with its bottom on
    z = 0, and the shelf advances by that unit's width plus `gap`; a unit that would cross `width`
    starts a new shelf, whose depth is the deepest unit it held.  Translating an object's ORIGIN moves
    its whole bounding box, so a unit's internal arrangement is untouched, and the cells are disjoint
    by construction - which is the guarantee the author asked for.  Units are placed deepest-first so
    the shelves stay tight.
    """
    items = sorted(unit_groups().items(), key=lambda kv: -(kv[1][1][1] - kv[1][0][1]))
    if width <= 0.0:
        area = sum((g[1][0] - g[0][0] + gap) * (g[1][1] - g[0][1] + gap) for _k, g in items)
        width = max(40.0, math.sqrt(max(area, 1.0)) * 1.3)
    x = y = row_depth = 0.0
    for _key, (lo, hi, objs) in items:
        dx, dy = hi[0] - lo[0], hi[1] - lo[1]
        if x > 0.0 and x + dx > width:
            x = 0.0
            y += row_depth + gap
            row_depth = 0.0
        delta = (x - lo[0], y - lo[1], -lo[2])           # ... and stand it on the ground plane
        for o in objs:
            o.location = (o.location[0] + delta[0], o.location[1] + delta[1],
                          o.location[2] + delta[2])
        x += dx + gap
        row_depth = max(row_depth, dy)
    return len(items), width, y + row_depth


def main():
    args = parse_args()
    dump = Path(args.dump).expanduser()
    out = Path(args.out).expanduser()
    repo = Path(__file__).resolve().parent.parent
    manifest = Path(args.manifest).expanduser() if args.manifest else (
        repo / 'Data' / 'bundle_manifest' / '04_bundle_resources.csv')
    if not manifest.exists():
        log('no manifest at %s - pass --manifest' % manifest)
        return 1
    report = []
    for o in list(bpy.data.objects):            # a headless Blender starts with Cube/Light/Camera
        bpy.data.objects.remove(o, do_unlink=True)

    # THE MERGE STEP (`--append`): every object, material, image and collection of the slices, which
    # is all the merged file needs - Blender resolves the shared materials and images by name/path, so
    # four slices' worth of catalogue collapse back onto one set.
    if args.append:
        t0 = time.time()
        for i, blob in enumerate(args.append):
            path = str(Path(blob).expanduser())
            # THE FIRST FILE BRINGS THE WHOLE CATALOGUE (every material and image the library must hold
            # even when no unit uses it); the others bring their objects, their collections and
            # whatever those objects actually reference, which Blender pulls in as dependencies.  Doing
            # it the obvious way - every slice's full catalogue, four times - makes each append
            # re-resolve ~1,600 materials against a set that is already complete, and the merge then
            # takes longer than the imports it was meant to speed up.
            full = (i == 0)
            with bpy.data.libraries.load(path, link=False) as (src, dst):
                dst.objects = src.objects
                dst.collections = src.collections
                if full:
                    dst.materials = src.materials
                    dst.images = src.images
            log('   appended %s%s' % (Path(path).name, '' if full else ' (objects and their deps)'))
        # ONE COLLECTION PER TOP FOLDER, however many slices arrived: Blender appends each slice's
        # `blocks` collection as `blocks.001`, so a four-slice merge browsed as four parallel trees.
        # Every `.00N` collection is drained into its stem and removed.
        groups = {}
        for c in list(bpy.data.collections):
            groups.setdefault(re.sub(r'\.\d{3}$', '', c.name), []).append(c)
        drained = 0
        for _stem, group in groups.items():
            if len(group) < 2:
                continue
            keep = sorted(group, key=lambda c: (len(c.name), c.name))[0]
            for c in group:
                if c is keep:
                    continue
                for o in list(c.objects):
                    keep.objects.link(o)
                    c.objects.unlink(o)
                bpy.data.collections.remove(c)
                drained += 1
        # AND THE RENAMED MATERIAL COPIES: Blender renames a clashing appended datablock (`m_apple.001`)
        # even when the content is the library's own.  Each copy is re-pointed at its plain twin and
        # removed, so the material browser shows one entry per name.
        renamed = 0
        for m in [x for x in bpy.data.materials if re.search(r'\.\d{3}$', x.name)]:
            plain = bpy.data.materials.get(re.sub(r'\.\d{3}$', '', m.name))
            if plain is None:
                continue
            for o in bpy.data.objects:
                for slot in o.material_slots:
                    if slot.material is m:
                        slot.material = plain
            bpy.data.materials.remove(m)
            renamed += 1
        if drained or renamed:
            log('   merged %d duplicate collection(s) and %d renamed material(s)' % (drained, renamed))
        # KEEP THE WHOLE CATALOGUE.  Appending does not carry `use_fake_user` across, and a save drops
        # every datablock with no users - so the merged file kept only the materials some object wore
        # (411 of 2,068) and lost the catalogue the author asked to be able to browse by name.
        for m in bpy.data.materials:
            m.use_fake_user = True
        log('   kept every material: %d' % len(bpy.data.materials))
        linked = {c.name for c in bpy.context.scene.collection.children}
        for c in bpy.data.collections:
            if c.name not in linked:
                bpy.context.scene.collection.children.link(c)
        if not args.no_layout:
            # AFTER the linking, and after a view-layer update: `matrix_world` is only live for objects
            # that are in the view layer, and an appended object that is not linked yet reports a stale
            # matrix - which is how the first merged layout produced 29,259 overlapping pairs.
            bpy.context.view_layer.update()
            n, w, d = spread_out(args.gap, args.layout_width)
            log('   laid out %d unit(s) on shelves %.0f wide by %.0f deep' % (n, w, d))
        out.parent.mkdir(parents=True, exist_ok=True)
        rp = Path(args.report).expanduser() if args.report else out.with_suffix('.report.txt')
        rp.write_text('Gauntlet library build (merged from %d slice(s))\n%s\n\n'
                      'objects    : %d\nmaterials  : %d\nimages     : %d\ncollections: %d\n'
                      % (len(args.append), '=' * 22, len(bpy.data.objects),
                         len(bpy.data.materials), len(bpy.data.images), len(bpy.data.collections)))
        bpy.ops.wm.save_as_mainfile(filepath=str(out))
        log('DONE (merged).  %s' % out)
        log('       %d object(s), %d material(s), %d image(s), %d collection(s) in %.1fs'
            % (len(bpy.data.objects), len(bpy.data.materials), len(bpy.data.images),
               len(bpy.data.collections), time.time() - t0))
        return 0

    rows = read_manifest(manifest)
    glbs, bodies, textures = build_indexes(dump)
    mat_names = [n for (t, n, _s) in rows if t == 'material']
    unit_names = [n for (t, n, _s) in rows if t == 'unit']
    log('manifest: %d resource(s) - levels and quilts excluded' % len(rows))
    log('dump    : %d unit GLB(s), %d texture image(s), %d material body(ies)'
        % (len(glbs), len(textures), len(bodies)))

    # 1. THE WHOLE MATERIAL CATALOGUE, whether or not a unit uses it, so the file can be browsed.
    images, t0 = {}, time.time()
    skipped_mats = 0
    for i, n in enumerate(mat_names, 1):
        if make_material(n, textures, images, args.pack, report, require_texture=True) is None:
            skipped_mats += 1
        if i % 1000 == 0:
            log('   %d / %d material(s)' % (i, len(mat_names)))
    mat_by_name = {n: True for n in mat_names}
    mat_by_base = {}
    for n in mat_names:
        mat_by_base.setdefault(base_of(n), n)
    log('materials: %d unique name(s), %d kept with a diffuse, %d SKIPPED as untextured (%.1fs)'
        % (len(mat_names), len(mat_names) - skipped_mats, skipped_mats, time.time() - t0))

    # 2. THE UNITS, one object group each, filed by their first path segment.
    colls, made, t0 = {}, 0, time.time()
    sk, sn = (0, 1)
    if args.slice:
        try:
            k, n = args.slice.split(':')
            sk, sn = int(k), int(n)
        except ValueError:
            log('--slice wants K:N, got %r' % args.slice)
            return 1
    for i, name in enumerate(unit_names):
        if args.filter and args.filter not in name:
            continue
        if i % sn != sk:                      # the parallel slices partition the scene by index
            continue
        if args.limit and made >= args.limit:
            break
        glb = glbs.get(name)
        if glb is None:
            report.append('NO GLB      %s' % name)
            continue
        try:
            import_unit(glb, name, collection_for(name, colls), textures, images, args.pack,
                        report, mat_by_name, mat_by_base, strict=args.strict_textures)
        except Exception as exc:
            report.append('IMPORT FAIL %s (%s)' % (name, exc))
            continue
        made += 1
        if made % 100 == 0:
            log('   %d unit(s) imported (%.1fs)' % (made, time.time() - t0))
    log('units   : %d imported in %.1fs' % (made, time.time() - t0))
    if not args.no_layout:
        bpy.context.view_layer.update()          # so every matrix_world is live before measuring
        units_spread, w, d = spread_out(args.gap, args.layout_width)
        log('layout  : %d unit(s) on shelves %.0f wide by %.0f deep, %.1f units of clearance between'
            ' them - no bounding boxes overlap' % (units_spread, w, d, args.gap))

    # PURGE THE LEFTOVERS.  Every GLB import creates a material per material name it carries; once the
    # library material of that name exists the importer's copy is renamed (`.001`) and left unbound.
    # Anything with no users that is either an imported stub or a GREY slot material (one the library
    # built for a slot and then skipped the object for) is noise in the material browser.
    junk = [m for m in bpy.data.materials
            if m.users == 0 and not m.use_fake_user
            and (not m.get('gauntlet_built') or not m.get('gauntlet_diffuse'))]
    for m in junk:
        bpy.data.materials.remove(m)
    log('purged  : %d unused material stub(s) and grey leftover(s)' % len(junk))

    rp = Path(args.report).expanduser() if args.report else out.with_suffix('.report.txt')
    skipped_objs = [line for line in report if line.startswith('SKIP NO TEXTURE')]
    missing_mats = [line for line in report if line.startswith('MISSING TEXTURE')]
    rp.write_text('Gauntlet library build\n%s\n\nunit resources : %d\nimported       : %d\n'
                  'materials      : %d kept with a diffuse (%d skipped as untextured)\n'
                  'objects skipped: %d (no texture on any slot)\n'
                  'missing names  : %d material(s) - every one is listed below\n'
                  'images loaded  : %d\n\n%s\n'
                  % ('=' * 22, len(unit_names), made, len(mat_names) - skipped_mats, skipped_mats,
                     len(skipped_objs), len(missing_mats), len(images),
                     '\n'.join(sorted(report)) or '(no problems)'))
    bpy.ops.wm.save_as_mainfile(filepath=str(out))
    log('DONE.  %s' % out)
    log('       %d object(s), %d material(s), %d image(s), %d collection(s); report: %s'
        % (len(bpy.data.objects), len(bpy.data.materials), len(bpy.data.images),
           len(bpy.data.collections), rp))
    return 0


if __name__ == '__main__':
    sys.exit(main())

