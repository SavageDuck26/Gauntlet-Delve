#!/usr/bin/env python3
"""
Build the author's OWN units from a Blender export, the way the engine packs them.

WHY THIS EXISTS (FINDINGS 9H.28).  A level places UNITS by hash; it cannot carry geometry.  So a
level authored from custom meshes only works if those meshes ship as unit resources - which is
what the game itself does, and what Data/CUSTOM_ASSET_LOADING_FINDINGS.md #10 proved in game.

The grouping rule is the one the author asked for, and it is the engine's own: A NODE'S NAME IS
THE UNIT.  Nodes whose names share a base name (`Floor`, `Floor.001`, `Floor.002`) are the same
unit placed several times, so they become ONE unit resource and N placements.  Blender's `.001`
and `#123` suffixes are stripped, exactly as level_from_glb resolves game unit names.

The mesh is spliced into a NATIVE TEMPLATE with glb_to_template_unit's own trick: keep the
template's trailer (collision actors, flow data, the 32-byte footer whose material hash is the
binding) and replace only its mesh section.  That is why the template choice matters - it
decides the physics and the material - and why a floor tile should be built from a floor tile.

AND THE MESH COUNT HAS TO MATCH (FINDINGS 9H.31).  A native unit's trailer is serialized for the
template's OWN mesh list, so the body must declare the same number of mesh blocks: splicing a
1-mesh body into a 2-mesh or 5-mesh template (crypt_pillar_01 has 2, crypt_stairs_low_4c has 5)
makes the engine build a mesh list with a non-zero size and a NULL array, and the first pass
that dereferences it crashes the load - `access read at 00000008`, RVA 0x00270259.  So the
generated mesh block is replicated to the template's mesh count (each block is self-contained:
its own vertex/element/index/shape/material tables).  `--no-duplicate-meshes` refuses instead,
which forces a template whose count is already 1.

The vertices are rotated into the ENGINE'S frame, because a unit's mesh is stored in engine space:
the record's rotation is applied to it at run time, and the game's own units are Z-up.  WHICH
rotation is MEASURED, not assumed: the averaged vertex normals say which way the export's mesh
data faces, and the change is the one that takes that up-direction onto the engine's +Z.  A
normal Blender +Y-up export (floors whose normals average to +Y) gets +90 about X, exactly as
before; a file exported with Z up, or one whose mesh data is already engine-space, gets 0 - and
assuming +90 there would have tilted every unit 90 degrees.  `--mesh-frame auto|y-up|engine`
overrides the measurement when there is nothing to measure.

Usage:
  build_own_units.py <export.glb> <template.unit> <base_name>=<unit/path> [...] --out <dir>
  build_own_units.py <export.glb> <template.unit> Floor=units/custom/x/floor --out=dir --mesh-frame=engine

A BOUNDING BOX OF ANY SIZE (FINDINGS 9H.114, route 1): `--collision-box=auto` uses the mesh's
own bbox, `--collision-box=dx,dy,dz` an explicit one (engine units).  The collider is the
template's compiled hull times the PLACEMENT's scale, so the builder writes a MULTIPLIER
M = (desired - 2*0.025) / hull and pre-scales the mesh by 1/M; the level multiplies each
placement's authored scale by M, so every instance keeps its visible size and the collider
becomes the box wanted.  A hull axis of zero (the floor template's z) is the 0.025 skin and
nothing else.

THE MESH IS MOVED ONTO THE TEMPLATE'S COLLIDER BOX (FINDINGS 9H.41), and the level builder puts the
placement back so nothing visible moves.  A splice's collider is the TEMPLATE's, and in game it sits
on the TEMPLATE's own geometry: the splash plane spliced into cryptsmooth_floor_4c_4c came out with
an 8x8 patch spanning x,y in [0,+8) at the unit's origin (9H.20, read with ActorProbe) and that
template's mesh box is exactly (0,0,0)->(8,8,0).  The author's tiles are centred on their origin
(-4..+4), so a tile built that way has its collider four units away in x and y: three quarters of
the visible tile has nothing under it and the player walks or falls straight through.  So the
generated mesh is moved by `template_box_min - mesh_box_min` in x and y, and the vector is written
to --offsets for level_from_glb.py to subtract from every placement - which leaves the level looking
exactly like Blender while the collider lands on the mesh.  `--no-collider-shift` builds the old way.
"""
import json
import numpy as np
import math
import struct

from bundle_tools import murmur_hash64      # the resource name hash (footer binding)
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'resource_tools'))

from phys_blob import edit_blob                                    # noqa: E402

from gltf_to_unit import encode_unit                       # noqa: E402
from glb_to_template_unit import (read_u32, splice_into_template,   # noqa: E402
                                  unit_mesh_end, UNIT_SIGNATURE)
# The SAME rules the level converter uses, IMPORTED rather than copied: the name filter
# (IGNORE_NAME_SUBSTRINGS / ignored_node), so a node the author marked as scratch is neither placed
# nor turned into a unit, and base_name, because these two tools disagreeing about what a node is
# called is exactly how a unit gets built under one name and resolved under another (9H.40).  That
# function also carries the author's LIB_ master convention now (9H.43).
from level_from_glb import (IGNORE_NAME_SUBSTRINGS, base_name, dev_kind_map,       # noqa: E402
                            ignored_node)

# The rotation about X, in degrees, that maps the export's mesh up onto the engine's +Z - i.e.
# exactly the inverse of the level tool's `deg_mesh` (level_from_glb.detect_mesh_up), which is
# what keeps a placed unit and the placement's record in the same frame.
UP_TO_DEG = {'+Y': 90, '-Y': -90, '+Z': 0, '-Z': 180}


def read_glb(path: Path):
    raw = path.read_bytes()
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


def accessor(js, bin0, index, kind):
    a = js['accessors'][index]
    bv = js['bufferViews'][a['bufferView']]
    comps = {'VEC3': 3, 'VEC2': 2, 'SCALAR': 1}[a['type']]
    fmt = {5126: 'f', 5125: 'I', 5123: 'H', 5121: 'B'}[a['componentType']]
    size = struct.calcsize(fmt)
    start = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    stride = bv.get('byteStride') or comps * size
    out = []
    for i in range(a['count']):
        base = start + i * stride
        out.append(struct.unpack_from('<' + fmt * comps, bin0, base))
    return out


# base_name LIVES IN level_from_glb NOW (imported above).  It was duplicated here once and the two
# copies drifted: this one stripped any tail starting with a digit, so `Spiral Road.002safdasdf` and
# its siblings collapsed into one unit built from the first piece's mesh (FINDINGS 9H.40).  That
# function also carries the author's LIB_ master convention (9H.43) - one rule in one place, so the
# level converter and this builder cannot disagree again.


# PHYSICS BY NAME  (the author's request: `_walkable` / `_collision` in an object's name, and
# nothing means walk-through).  THE BUILDER CANNOT INVENT A COLLIDER - a unit's physics IS its
# template's trailer, carried over verbatim - so a role selects WHICH TEMPLATE the mesh is
# spliced into, and the template's own trailer decides the collider, the nav type and the
# material binding (FINDINGS 9H.19, 9H.20, 9H.31).  Measured on shipped units, the trailer's
# SECOND WORD is the physics blob's size and 0 means "no physics":
#
#     cryptsmooth_floor_4c_4c   80 B   nav 'floor'     a walkable patch (9H.20 mapped it)
#     crypt_wall_2c            136 B   nav 'blocker'   solid
#     crypt_pillar_01          164 B   nav 'blocker'   solid
#     crypt_stairs_low_4c      220 B   nav 'slope'     walkable slope
#     decals/decal, fog_volume  80 B   nav 'ignore'    (a name rule forces 'ignore')
#     lights/light, skydome      0 B   no nav string   NO PHYSICS - walk-through
#
# So `--physics-template=walkable=<unit>` and friends point at templates whose trailers carry the
# physics wanted, and `_walkable`/`_collision` in a name pick between them.
PHYSICS_ROLES = ('walkable', 'collision', 'none')
NAME_ROLES = (('_walkable', 'walkable'), ('_collision', 'collision'))

# HOW MANY VERTICES ONE MESH BLOCK MAY HOLD (FINDINGS 9H.39).  Sixteen-bit indices are what the
# engine's own data uses, and it never goes past them: across 1,242 mesh blocks in 582 shipped
# units EVERY index is 2 bytes and the largest mesh the game ships is 15,972 verts.  This toolkit
# used to write 32-bit indices past 65,535 - and the only two meshes that ever needed it (the
# 157,180-vert spiral road and the 74,536-vert chains) are the two that render corrupted, the road
# going wrong from about 65,536/157,180 = 42% in.  So a node that exports past this is REFUSED here
# rather than written: split the object in Blender (each piece becomes its own unit, which is how
# the game's own content is built) so every piece is comfortably under the limit.  NOTE the
# exporter inflates the count - the spiral road is 62,368 verts in Blender and 157,180 in the GLB -
# so judge it by what the build prints, not by Blender's counter.
MAX_VERTS_PER_MESH = 65535

# The skin the engine adds around a fitted collider box (measured in game, FINDINGS 9H.46).
SKIN = 0.025


def role_of(base: str, per_base: dict) -> str:
    """Which physics role a base name asks for: the name flag, then the config, then 'none'."""
    low = base.lower()
    for needle, role in NAME_ROLES:
        if needle in low:
            return role
    return per_base.get(base, 'none')


def physics_of(unit_bytes: bytes) -> str:
    """What physics a built unit wears, read back out of its own trailer.

    Reported so a build says what each unit actually got instead of what was intended: the
    physics blob's size (the trailer's second word) and the nav type string.  See PHYSICS_ROLES
    for the measured reference values.
    """
    try:
        tr = unit_bytes[unit_mesh_end(unit_bytes):]
        size, = struct.unpack_from('<I', tr, 4)
        shapes = struct.unpack_from('<I', tr, 12)[0] if size >= 8 else None
        actors = struct.unpack_from('<I', tr, 8 + size)[0] if 12 + size <= len(tr) else None
        nav = next((w.decode() for w in (b'floor', b'blocker', b'slope', b'ignore') if w in tr),
                   None)
        return ('physics %4d B, shapes %s, actors %s, nav %s'
                % (size, shapes if shapes is not None else '?',
                   actors if actors is not None else '?',
                   ('%r' % nav) if nav else '(none)'))
    except Exception as exc:                                     # noqa: BLE001
        return 'physics UNREADABLE (%s)' % exc


def strip_physics(tpl_bytes: bytes) -> bytes:
    """A copy of a template with its collider disabled: `--physics-template=none=strip:PATH`.

    WHY.  The three shipped units whose trailer declares no physics at all (skydome, light,
    light_proxies) all have a footer that names the unit itself instead of a MATERIAL SWATCH, so a
    mesh wearing one loses its material binding - and `lights/light` drags light flow in as well
    (measured: the trailer carries 'FlowCallbacks' and 'light').  Stripping keeps the template's
    neutral swatch/footer and removes only its collider, which is what "no collision" means.

    THE CORRECT TRAILER LAYOUT (FINDINGS 9H.114, re-confirmed 2026-11-03):
        +0              u32 section-1 count
        +4              u32 section-2 (physics blob) size
        +8 .. +8+size   the physics blob
        +8+size         u32 section-3 (actor table) count
        ...             actor entries: u32 inline + u32 subcount + subcount*u32
        ...             data/nav/footer suffix (includes the 'floor'/'ignore' string)

    The earlier implementation read the blob at +16 and wrote a count at +12.  Both are eight
    bytes late: +12 is inside the blob.  It therefore left the real actor table intact while
    claiming there were no actors.  That is the crash that made `strip:` look unsafe
    (FUN_00402e10+0x3C, a container resize; FINDINGS 9H.38.1-9H.38.1.2).

    WHAT THIS DOES NOW
      * writes section-2 size 0 and removes the whole blob - the exact state of the shipped
        zero-physics units (light / skydome / light_proxies);
      * removes the actor-table entries together with its count, so the suffix that follows
        (transforms, data table, nav string/hash, footer swatch) starts exactly where a reader
        with count=0 expects it.  Removing the blob while KEEPING the entries is what made the
        old strip crash; the two sections have to go together;
      * rewrites the generated nav type to 'ignore' as both the ASCII word and its 32-bit thin
        hash (the value the game's own builder writes for a unit that collides with nothing;
        FINDINGS 9H.19/9H.114) - this is NAV ONLY, not the collider;
      * rewrites the REAL collision-material table to 'no_collision'.  That table is the
        hash table AFTER the actor-object array, at +0x1c/+0x20; the object stream's third
        word is the material index (blocker: 1 -> stone, 2 -> wall).  The standing plank's
        material index is 1 -> 'default'; its 'ignore' entry is index 2 and is NOT referenced,
        which is exactly why rewriting 'ignore' alone left every custom unit colliding.

    The template must be static (section-1 count 0).  A section-1 count of 1 is the
    skeleton/animation flag measured by the 2026-11-03 animation-blender crash (0x28452E):
    such a unit takes FUN_00428b90 -> FUN_00685f40 and must not be used as `none`.
    """
    end = unit_mesh_end(tpl_bytes)
    body, tr = tpl_bytes[:end], tpl_bytes[end:]
    if len(tr) < 8:
        return tpl_bytes                       # no trailer at all: there is no physics to strip
    sec1_count, size = struct.unpack_from('<II', tr, 0)
    if sec1_count != 0:
        raise SystemExit(
            'cannot strip physics: template section-1 count is %d, not 0.  That is the '
            'skeleton/animation flag and a stripped copy would still take the animation-blender '
            'path (the 0x28452E crash).  Pick a static template.' % sec1_count)
    # A zero-size blob still has the actor object and material table below; do not return
    # early, or an already-stripped template keeps its `default`/`ignore` material.
    if 8 + size + 4 > len(tr):
        raise SystemExit('cannot strip physics: the trailer claims %d blob bytes and has %d'
                         % (size, len(tr) - 8))

    # Section 2: remove the blob, not just its shapes.  The shipped zero-physics units
    # (lights/light, skydome, core/rendering/light_proxies) all have size 0 here; that is the
    # engine's known-good "no collision" state.  The 24-byte preamble is
    # 0, count, format, size, 0, u16 1, u16 32767, and +4 is the actor/shape count
    # (FINDINGS 9H.114/9H.125).
    blob = tr[8:8 + size]
    if size >= 8:
        old_shapes, = struct.unpack_from('<I', blob, 4)
        print('   strip   : blob %d B, shape count %d -> section removed (size -> 0)'
              % (size, old_shapes))
    else:
        print('   strip   : blob already 0 B; material table still checked')

    # Section 3: count then entries.  Remove the entries together with the count so the suffix
    # begins where a count=0 reader expects it.  Removing the blob but KEEPING the actor entries
    # is what made the old strip crashes (9H.38.1-9H.38.1.2): the reader saw its actor count but
    # the bytes after it were no longer an actor table.  Both sections go together.
    off = 8 + size
    actor_count, = struct.unpack_from('<I', tr, off)
    off += 4
    entries_start = off
    for _ in range(actor_count):
        if off + 8 > len(tr):
            raise SystemExit('cannot strip physics: truncated actor table at +0x%x' % off)
        sub, = struct.unpack_from('<I', tr, off + 4)
        off += 8 + sub * 4
    if off > len(tr):
        raise SystemExit('cannot strip physics: actor table overran the trailer')
    suffix = bytearray(tr[off:])
    print('   strip   : actor table %d entr%s (%d B) removed with the blob, suffix at +0x%x'
          % (actor_count, 'y' if actor_count == 1 else 'ies', off - entries_start, off))

    # The nav type is GENERATED metadata - the game's own builder writes "ignore" when a unit
    # collides with nothing (FINDINGS 9H.19) - so a stripped unit claims walkable AI nav no more.
    # The value is an 8-byte padded field, which is why the match includes its NULs (a material
    # name like m_cryptsmooth_floor_01 must not match).
    for word, padded in (('floor', b'floor\x00\x00\x00'), ('slope', b'slope\x00\x00\x00'),
                         ('blocker', b'blocker\x00')):
        at = suffix.find(padded)
        if at >= 0:
            suffix[at:at + 8] = b'ignore\x00\x00'
            print('   strip   : nav %s -> ignore' % word)
            break

    # The trailer also stores the nav type as a 32-bit THIN HASH - murmur64A(name, 0) >> 32
    # (FINDINGS 9H.114).  The string rewrite above is not enough on its own: the old floor hash
    # remained in the data table and ActorProbe read the unit as nav 'floor' even though the text
    # said 'ignore'.  Rewrite every generated nav hash in the suffix, leaving unknown hashes alone.
    def thin(name: str) -> int:
        return (murmur_hash64(name) >> 32) & 0xFFFFFFFF
    ignore_hash = thin('ignore')
    replaced = 0
    nav_hashes = {thin('floor'): 'floor', thin('slope'): 'slope', thin('blocker'): 'blocker'}
    for i in range(0, len(suffix) - 3, 4):
        value, = struct.unpack_from('<I', suffix, i)
        if value in nav_hashes:
            struct.pack_into('<I', suffix, i, ignore_hash)
            replaced += 1
    if replaced:
        print('   strip   : %d nav thin hash(es) -> ignore (0x%08x)' % (replaced, ignore_hash))

    # THE REAL COLLIDER IS THE MATERIAL TABLE, NOT THE NAV WORD.  The actor-object array
    # follows the 20-byte table we just removed.  The hash table after it starts with 1,
    # then a 4-byte key, then the actor template ('static') at +0x08 and the MATERIAL
    # table at +0x1c / +0x20.  The object stream's third word is the material index
    # (blocker 1 -> stone, 2 -> wall); its fourth word is the actor index (0 -> static).
    # Standing/walkable index 1 -> default.  Their 'ignore' entry is index 2 and is NOT
    # referenced, so the old ignore rewrite cannot disable the collider.  Locate the hash
    # table through the real parser instead of guessing from the suffix start.
    try:
        from unit_physics import parse_trailer_sections
        sections = parse_trailer_sections(tpl_bytes)
    except Exception:                                            # noqa: BLE001
        sections = {}
    table_off = sections.get('actor_hash_table_offset')
    if table_off is not None and table_off >= off:
        material_off = (table_off - off) + 0x1c
        no_collision_hash = thin('no_collision')
        for slot in (0, 4):
            at = material_off + slot
            if at + 4 <= len(suffix):
                old, = struct.unpack_from('<I', suffix, at)
                if old != no_collision_hash:
                    struct.pack_into('<I', suffix, at, no_collision_hash)
                    print('   strip   : material[%d] 0x%08x -> no_collision 0x%08x'
                          % (slot // 4, old, no_collision_hash))

    # sec1_count (unchanged) | blob size 0 | actor count 0 | the original suffix.
    # This is the exact structural shape of a shipped zero-physics unit.
    new_tr = struct.pack('<II', sec1_count, 0) + struct.pack('<I', 0) + bytes(suffix)
    return body + new_tr


def apply_collider_edits(unit_bytes: bytes, ops: dict) -> bytes:
    """Rewrite the spliced template's physics blob IN PLACE - `scale` resizes, `type` re-types.

    WHY THIS IS THE SAFE HALF (FINDINGS 9H.46).  A unit's collider is the template's blob, spliced in
    verbatim, so a walkable tile whose faces the author deleted still presents the template's full
    8x8 patch - the overextension this work exists to fix.  The blob is quantised geometry (signed
    16-bit at 1/32768) ending in a shape-type word, and both edits change WORDS, never lengths, so the
    u32 table and the 32-byte footer after the blob stay exactly where the engine expects them.  The
    one route that failed, `strip:`, removed bytes and moved the trailer - that is the difference.

    Built for calibration first: the same floor blob on two kinds, one scaled by 0.5 and one by 2.0,
    reads back from ActorProbe as their half_extents, and the ratio between them IS the unit.
    """
    scale = float(ops.get('scale', 1.0))
    shape = None if ops.get('type') is None else int(ops['type'])
    mask = str(ops.get('mask', 'lo'))      # WHICH words scale: the +/-1.0 family, the small ones, both
    end = unit_mesh_end(unit_bytes)
    trailer = unit_bytes[end:]
    if len(trailer) < 16:
        raise SystemExit('collider edit: the unit has no trailer')
    size, = struct.unpack_from('<I', trailer, 4)
    if size == 0:
        raise SystemExit('collider edit: this unit declares no physics to edit (0 B)')
    if 16 + size > len(trailer):
        raise SystemExit('collider edit: the trailer claims %d bytes of physics and has %d'
                         % (size, len(trailer) - 16))
    edited = edit_blob(trailer[16:16 + size], scale=scale, shape=shape, mask=mask)
    return unit_bytes[:end] + trailer[:16] + edited + trailer[16 + size:]


def load_template(spec: Path) -> bytes:
    """A role's template bytes.  `strip:PATH` means "that template with its physics removed"."""
    text = str(spec)
    if text.startswith('strip:'):
        inner = Path(text.split(':', 1)[1])
        data = strip_physics(inner.read_bytes())
        if read_u32(data, 0) != UNIT_SIGNATURE:
            raise SystemExit('%s is not a unit file' % inner)
        return data
    data = spec.read_bytes()
    if read_u32(data, 0) != UNIT_SIGNATURE:
        raise SystemExit('%s is not a unit file' % spec)
    # A SPLICE HAS NO SKELETON.  Section 1 of the trailer is the skeleton/animation section;
    # a nonzero count makes the engine take FUN_0045ac30's `[resource+0x168]` branch, which
    # creates the animation blender.  weapon03 (section-1 = 1) crashed the quilt at 0x28452E
    # because that singleton was NULL during the load (FINDINGS 9H.131).  A generated body is
    # a single static mesh block, so a skeletal template can never be correct here.
    sec1 = read_u32(data, unit_mesh_end(data))
    if sec1 != 0:
        raise SystemExit(
            '%s has trailer section-1 count %d (skeleton/animation).  A generated single-mesh '
            'body has no skeleton and this template would take the animation-blender path; '
            'the 0x28452E crash is that path.  Use a static template (section-1 0).'
            % (spec, sec1))
    return data


def template_mesh_bbox(data: bytes):
    """min/max of every vertex of a native unit - the box a splice's collider is built around.

    FINDINGS 9H.41.  A splice's collider is the TEMPLATE's, compiled into its trailer, and in game
    it sits ON THE TEMPLATE'S OWN GEOMETRY: the splash plane spliced into cryptsmooth_floor_4c_4c
    came out with an 8x8 collider patch spanning x,y in [0,+8) at the unit's origin (9H.20, read
    with ActorProbe), and this template's mesh box is exactly (0,0,0) -> (8,8,0).  So the template's
    box is where a splice has to put its own geometry, and that is what collider_shift returns.
    """
    lo = [1e30, 1e30, 1e30]
    hi = [-1e30, -1e30, -1e30]
    off = 8
    for _ in range(read_u32(data, 4)):
        vbuf = read_u32(data, off)
        start = off + 4
        # A mesh block is [size][vertex bytes][8][count][stride][element_count][elements*17][12]
        # [index_count][index_size][indices][shape_count][shapes*16][28][materials].  Each
        # vertex's POSITION is its first 12 bytes (a normal and a UV follow it).
        count = read_u32(data, start + vbuf + 8)
        stride = read_u32(data, start + vbuf + 12)
        for i in range(count):
            p = struct.unpack_from('<3f', data, start + i * stride)
            for k in range(3):
                lo[k] = min(lo[k], p[k])
                hi[k] = max(hi[k], p[k])
        off = start + vbuf + 8
        off += 12 + read_u32(data, off + 8) * 17 + 12          # vertex elements
        off += 8 + read_u32(data, off + 4)                     # the index buffer
        off += 4 + read_u32(data, off) * 16 + 28               # shapes, and their 28-byte tail
        material_count = read_u32(data, off)
        off += 4
        for _ in range(material_count):
            off += 4 + read_u32(data, off)
    return lo, hi


def collider_shift(tpl: bytes, positions, z_mode: str = 'center') -> list:
    """How far a generated mesh has to move for the template's collider to land on it.

    X and Y only by default, and that is deliberate: the collider of every floor template this
    toolkit uses is a HORIZONTAL patch (the floor's is 8x8 at z = 0), so x,y decide whether there
    is anything under the player, while z is the height that patch sits at - which the author
    already controls with the object's own z.  Aligning z as well would sink a walkable patch to
    the underside of a thick slab and raise a prop off the floor.

    `z_mode` is for a horizontal patch that must sit on a THICK object's surface: 'top' moves the
    mesh so its top is the template's z = 0 plane (the level then moves the placement up, so the
    visual does not move); 'bottom' does the same for the underside; 'center' is the old behaviour.
    """
    lo, _hi = template_mesh_bbox(tpl)
    gen_lo = positions.min(axis=0)
    gen_hi = positions.max(axis=0)
    if z_mode == 'top':
        z = -float(gen_hi[2])
    elif z_mode == 'bottom':
        z = -float(gen_lo[2])
    else:
        z = 0.0
    return [float(lo[0] - gen_lo[0]), float(lo[1] - gen_lo[1]), z]


def collision_family(name: str) -> str:
    """The family key a `_cbb` marker applies to: `LIB_Plank.001_cbb_mirror` -> `Plank`.

    The author marks a MASTER (`LIB_Standing_Plank_cbb`) and expects its numbered/mirrored
    variants to follow; the family is the name with the LIB_ prefix, the `_cbb` flag, Blender's
    numeric suffix, the `_mirror` convention and its `_x`/`_y`/`_xy` bakes all off.  This is the
    same policy key build_level_mod.py uses, so a marked master and its variants cannot disagree.
    """
    if ' (node ' in name:
        name = name.split(' (node ', 1)[0]
    b = base_name(name)
    for suffix in ('_mirror_xy', '_mirror_x', '_mirror_y', '_mirror'):
        if b.endswith(suffix):
            b = base_name(b[:-len(suffix)])
            break
    return b


def parse_collision_spec(text: str):
    """`auto` or `dx,dy,dz` -> ('auto', None) / ('size', [x,y,z])."""
    text = text.strip()
    if text.lower() == 'auto':
        return 'auto', None
    parts = [p for p in text.replace('x', ',').split(',') if p.strip()]
    if len(parts) != 3:
        raise SystemExit('--collision-box wants auto or dx,dy,dz, got %r' % text)
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        raise SystemExit('--collision-box wants numbers, got %r' % text)
    if any(v <= 0 for v in vals):
        raise SystemExit('--collision-box extents must be positive, got %r' % text)
    return 'size', vals


def collision_box_scales(positions, tpl: bytes, spec, template_size=None):
    """The mesh pre-scale and record-scale MULTIPLIER a bounding-box collider needs (9H.114).

    A unit's collider is the TEMPLATE's compiled hull, sized in the unit's own frame and then
    multiplied by the PLACEMENT's scale (measured: half_extents = hull/2 * scale + 0.025).
    So to make the collider the box wanted, while leaving the visible mesh exactly where the
    author put it, for EVERY placement - including instances whose authored scale differs:

        M = (desired_extents - 2*skin) / hull_extents     record scale = authored_scale * M
        D = 1 / M                                        mesh pre-scale

    The record then renders (s_auth * M) * (v / M) = s_auth * v (the original mesh) and the
    collider renders (s_auth * M) * hull + skin = s_auth * desired_extents + skin.  Because D
    does not contain the authored scale, ONE pre-scaled mesh serves every instance of the
    unit, which is what the scattered planks need.  Non-uniform M is measured to work (9H.47:
    a pillar at scale (0.92, 0.92, 0.1) read back (0.645, 0.699, 0.292)).

    Returns (mesh_scale, record_multiplier, hull_extents, mesh_extents, desired_extents,
    flat_axes).  A hull axis of zero - a floor template, whose collider is a patch - is left
    unscaled and listed in `flat_axes`: its collider is the 0.025 skin and nothing else.
    """
    lo = positions.min(axis=0)
    hi = positions.max(axis=0)
    mesh_ext = [float(hi[i] - lo[i]) for i in range(3)]
    if template_size is None:
        tlo, thi = template_mesh_bbox(tpl)
        hull = [float(thi[i] - tlo[i]) for i in range(3)]
    else:
        hull = [float(v) for v in template_size]
    desired = mesh_ext if spec[0] == 'auto' else [float(v) for v in spec[1]]

    mesh_scale, record, flat = [], [], []
    for i in range(3):
        if hull[i] <= 1e-6:
            record.append(1.0)
            mesh_scale.append(1.0)
            flat.append(i)
            continue
        # The collider is hull*scale + 2*skin wide.  A desired box at or below the skin cannot
        # be made smaller than the skin, so clamp the multiplier to the 1e-3 floor rather than
        # silently leaving the full hull in place (a flat template's zero hull is the case above).
        target = max(desired[i] - 2 * SKIN, 1e-4)
        m = max(target / hull[i], 1e-3)
        if m > 1e3:
            raise SystemExit(
                'collision box: axis %s wants a record multiplier of %.6g (desired %.4g, '
                'template hull %.4g).  That is outside 0.001..1000 - pick a template whose '
                'hull is closer to the box wanted, or pass --collision-template-size.' %
                ('xyz'[i], m, desired[i], hull[i]))
        record.append(m)
        mesh_scale.append(1.0 / m)
    return mesh_scale, record, hull, mesh_ext, desired, flat


def rotate_x(verts, deg):
    """Rotate vertices about X by a multiple of 90 degrees: the file's mesh frame -> engine.

    The four cases, and what each one means:
        +90   (x, y, z) -> (x, -z, y)     the export is Y-up: every normalised Blender
                                          export, and what every unit built so far used
        -90   (x, y, z) -> (x, z, -y)     Y-up but upside down (the old Base.glb's floor
                                          normals averaged to (0, -1, 0))
        0     unchanged                   the mesh data is ALREADY engine-space (Z-up)
        180   (x, y, z) -> (x, -y, -z)    engine-space but upside down
    """
    if deg == 0:
        return [(v[0], v[1], v[2]) for v in verts]
    if deg == 90:
        return [(v[0], -v[2], v[1]) for v in verts]
    if deg == -90:
        return [(v[0], v[2], -v[1]) for v in verts]
    return [(v[0], -v[1], -v[2]) for v in verts]


def mesh_up(js, bin0):
    """Which way the export's MESH DATA faces, from the averaged vertex normals.

    Returns (a signed axis name, an explanation).  A floor tile's averaged normal IS the mesh's
    up direction, and it is the one measurement that says which of the four rotations above the
    file needs - the same measurement level_from_glb makes for the record's rotation, so the
    unit and its placement cannot disagree.

    Only FLAT geometry votes.  A prop's normals cancel out (the crane's average to (0, 0.014,
    0.002), a stair's to (-0.004, -0.253, 0.264)) - so the votes come from the floors, which is
    exactly the geometry that answers the question.
    """
    votes = {}
    for node in js['nodes']:
        if 'mesh' not in node:
            continue
        for prim in js['meshes'][node['mesh']]['primitives']:
            if 'NORMAL' not in prim['attributes']:
                continue
            acc = js['accessors'][prim['attributes']['POSITION']]
            ext = [acc['max'][i] - acc['min'][i] for i in range(3)]
            if max(ext) <= 0.0 or min(ext) > 0.05 * max(ext):
                continue                       # a prop or a cube: no evidence about up
            ns = accessor(js, bin0, prim['attributes']['NORMAL'], 'VEC3')
            if len(ns) < 3:
                continue
            avg = [sum(v[i] for v in ns) / len(ns) for i in range(3)]
            if math.sqrt(sum(c * c for c in avg)) < 0.5:
                continue
            best, best_v = None, 0.7
            for i, name in enumerate(('+X', '-X', '+Y', '-Y', '+Z', '-Z')):
                sign = -1.0 if i % 2 else 1.0
                if sign * avg[i // 2] > best_v:
                    best, best_v = name, sign * avg[i // 2]
            if best:
                votes[best] = votes.get(best, 0) + 1
    if not votes:
        return None, ('no flat mesh with usable normals - nothing to measure, so the meshes are '
                      'assumed to be in the same frame as a normal Blender +Y-up export')
    top = max(votes, key=lambda k: votes[k])
    return top, ('%d flat mesh normal(s) average to %s - the MESH data is %s'
                 % (votes[top], top,
                    'engine-space (Z-up) already' if top in ('+Z', '-Z')
                    else 'Y-up, so the vertices need rotating into the engine\'s frame'))


def main():
    argv = sys.argv[1:]
    if len(argv) < 4:
        print(__doc__)
        return 1
    glb, template = Path(argv[0]), Path(argv[1])
    mapping, out_dir, frame, duplicate_meshes = {}, None, 'auto', True
    dev = '--dev-units' in argv[2:]        # --dev-units: group by the dev key (9H.52)
    # `--force-none`: every visual unit gets the no-collision trailer, even a name that carries
    # `_walkable`/`_collision`.  Used by the oriented-proxy route: the LEVEL records are the only
    # colliders, so a visual unit must never carry a second one.
    force_none = '--force-none' in argv[2:]
    # ^ PRE-SCANNED, NOT SET WHEN THE FLAG IS REACHED.  --dev-units comes LAST on the command line
    # build_level_mod writes, but the `BASE=UNIT` positionals are parsed FIRST - so setting `dev` at
    # the flag left key_of() still on base_name() while the mapping was built, and `Plank.001`,
    # `Plank.002` ... all became `Plank`.  Every plank unit path then pointed at the group `Plank` and
    # shipped LIB_Plank's 124-vertex mesh: measured, plank_001..004 were byte-identical (md5
    # eca4dea3ac) while the GLB held 124/226/159/224/226/163/117/165.  THE AUTHOR'S RULE: a `LIB_`
    # object is ALWAYS its own unit, so the numeric suffix must not merge them.
    templates, physics_by_base, templates_by_base = {}, {}, {}
    collider_edits = {}                    # BASE -> {'scale': k, 'type': n}, --collider-edit (9H.46)
    offsets_out, collider_shift_on = None, True
    bind_material = {}          # BASE -> material resource path (--bind-material)
    mesh_material = None        # --material-name: the name written into the MESH BLOCK
    collision_box = None        # --collision-box=auto|dx,dy,dz (bbox route, FINDINGS 9H.114)
    collision_z = 'center'      # --collision-z=top|center|bottom: where a flat patch sits
    collision_template_size = None  # --collision-template-size=hx,hy,hz (hull override)
    collision_scales_out = None     # --collision-scales-out: unit path -> record scale
    collision_scales = {}


    def key_of(name: str) -> str:
        """This CLI's key for a kind: VERBATIM under --dev-units, else base_name.

        A dev key is per NODE ('Floor (node 812)'), so it must not go through
        base_name - that strips a numeric tail and would fold nodes together, which
        is the whole thing dev mode is there to stop (FINDINGS 9H.52).
        """
        return name if dev else base_name(name)

    for a in argv[2:]:
        if a == '--dev-units':
            dev = True
            continue
        if a == '--force-none':
            continue
        if a == '--out':
            continue
        if a.startswith('--out='):
            out_dir = Path(a.split('=', 1)[1])
        elif a == '--no-duplicate-meshes':
            duplicate_meshes = False
        elif a.startswith('--material-name='):
            # THE MESH BLOCK'S OWN MATERIAL STRING IS WHAT THE RENDERER RESOLVES (FINDINGS
            # 9H.85): every custom unit has been naming a Blender label ('m_standing_plank'),
            # which is not a resource - hence magenta on the custom content only, while the
            # game's own units (their own real names) draw normally.
            mesh_material = a.split('=', 1)[1].strip()
        elif a.startswith('--bind-material='):
            # THE MATERIAL BINDS THROUGH THE UNIT'S 32-BYTE FOOTER, not the level record
            # (FINDINGS 16.2, root cause #3).  footer = 04 00 00 00 | 12 zeros |
            # u64 material name hash | 8 zeros, so the hash goes at unit[-16:-8].
            spec_ = a.split('=', 1)[1]
            if '=' not in spec_:
                raise SystemExit('--bind-material wants BASE=MATERIAL')
            b_, m_ = spec_.split('=', 1)
            bind_material[b_.strip()] = m_.strip()
        elif a == '--no-collider-shift':
            collider_shift_on = False
        elif a.startswith('--offsets='):
            offsets_out = Path(a.split('=', 1)[1])
        elif a.startswith('--collision-box='):
            collision_box = parse_collision_spec(a.split('=', 1)[1])
        elif a.startswith('--collision-z='):
            collision_z = a.split('=', 1)[1].strip().lower()
            if collision_z not in ('top', 'center', 'bottom'):
                raise SystemExit('--collision-z wants top, center or bottom')
        elif a.startswith('--collision-template-size='):
            vals = [v for v in a.split('=', 1)[1].replace('x', ',').split(',') if v.strip()]
            if len(vals) != 3:
                raise SystemExit('--collision-template-size wants hx,hy,hz')
            collision_template_size = [float(v) for v in vals]
        elif a.startswith('--collision-scales-out='):
            collision_scales_out = Path(a.split('=', 1)[1])
        elif a.startswith('--mesh-frame='):
            frame = a.split('=', 1)[1]
            if frame not in ('auto', 'y-up', 'engine'):
                raise SystemExit('--mesh-frame wants auto, y-up or engine')
        elif a.startswith('--template='):
            # A PER-KIND TEMPLATE OVERRIDE: the same lever as a role's template, but for ONE kind.
            # A role chooses the collider for everything that falls in it, so today a solid prop and
            # a flat tile share one template - and the game ships both kinds of collider (a flat
            # patch is 2-3 pieces, a box is 6, see FINDINGS 9H.45).  Until a blob can be WRITTEN,
            # this is how a kind gets the closest collider the game already has.
            spec = a.split('=', 1)[1]
            if '=' not in spec:
                raise SystemExit('--template wants BASE=SPEC, got %r' % spec)
            name, spec_path = spec.split('=', 1)
            templates_by_base[key_of(name)] = spec_path
        elif a.startswith('--collider-edit='):
            # EDIT A TEMPLATE'S PHYSICS BLOB IN PLACE (FINDINGS 9H.46): BASE=scale:0.5,type:4.
            # `scale` multiplies the blob's distance words, `type` replaces its shape word - both
            # length-preserving, which is what makes them safe where removing bytes crashed the load.
            spec = a.split('=', 1)[1]
            if '=' not in spec:
                raise SystemExit('--collider-edit wants BASE=OPS, got %r' % spec)
            name, ops_text = spec.split('=', 1)
            ops = {}
            for field in ops_text.split(','):
                if ':' not in field:
                    raise SystemExit('--collider-edit op wants field:value, got %r' % field)
                fname2, value = field.split(':', 1)
                if fname2 not in ('scale', 'type', 'mask'):
                    raise SystemExit('--collider-edit field must be scale, type or mask, got %r'
                                     % fname2)
                if fname2 == 'scale':
                    ops[fname2] = float(value)
                elif fname2 == 'type':
                    ops[fname2] = int(value)
                else:
                    ops[fname2] = value        # mask: hi | lo | all - WHICH words scale (9H.48)
            collider_edits[key_of(name)] = ops
        elif a.startswith('--physics-template='):
            # which native unit to splice into for a physics role: the template's trailer IS the
            # collider, so this is the only lever the builder has (see PHYSICS_ROLES)
            spec = a.split('=', 1)[1]
            if '=' not in spec:
                raise SystemExit('--physics-template wants ROLE=PATH, got %r' % spec)
            role, path = spec.split('=', 1)
            if role not in PHYSICS_ROLES:
                raise SystemExit('--physics-template role must be one of %s'
                                 % ', '.join(PHYSICS_ROLES))
            templates[role] = Path(path)
        elif a.startswith('--physics='):
            spec = a.split('=', 1)[1]           # BASE=ROLE, the fallback for a name with no flag
            if '=' not in spec:
                raise SystemExit('--physics wants BASE=ROLE, got %r' % spec)
            name, role = spec.split('=', 1)
            if role not in PHYSICS_ROLES:
                raise SystemExit('--physics role must be one of %s' % ', '.join(PHYSICS_ROLES))
            physics_by_base[key_of(name)] = role
        elif '=' in a:
            name, path = a.split('=', 1)
            mapping[key_of(name)] = path
        elif out_dir is None and '/' in a:
            out_dir = Path(a)
    if templates and set(templates) != set(PHYSICS_ROLES):
        raise SystemExit('--physics-template must give all of %s (missing: %s)'
                         % (', '.join(PHYSICS_ROLES),
                            ', '.join(r for r in PHYSICS_ROLES if r not in templates)))
    if not mapping or out_dir is None:
        print('need <base>=<unit/path> pairs and --out <dir>')
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)

    js, bin0 = read_glb(glb)
    # THE `_cbb` FAMILIES (author's convention, 2026-11-03): a marker on a master covers its
    # numbered/mirrored variants.  Computed from the raw node names, before base_name strips it.
    cbb_families = {
        collision_family(n.get('name', ''))
        for n in js.get('nodes', [])
        if '_cbb' in n.get('name', '').lower()
        and '_inst' not in n.get('name', '').lower()
        and not ignored_node(n.get('name', ''))
    }
    if frame == 'auto':
        up, why = mesh_up(js, bin0)
    else:
        up, why = {'y-up': '+Y', 'engine': '+Z'}[frame], \
            'FORCED by --mesh-frame %s' % frame
    deg = UP_TO_DEG.get(up or '+Y', 90)
    if up is None:
        deg = 90                               # the historical behaviour, and it is stated
    elif up in ('+X', '-X'):
        print('WARNING: the flat meshes face %s, which no rotation about X can turn into the'
              ' engine\'s +Z - building them as if they were Y-up (+90).  Re-export the level'
              ' with its up axis on Y or Z.' % up)
        deg = 90
    groups = {}
    ignored = []
    dev_keys = dev_kind_map(js) if dev else {}
    for idx, node in enumerate(js['nodes']):
        if 'mesh' not in node:
            continue
        if ignored_node(node.get('name', '')):
            ignored.append(node.get('name', ''))
            continue
        b = dev_keys.get(idx, base_name(node.get('name', ''))) if dev \
            else base_name(node.get('name', ''))
        if b in mapping:
            groups.setdefault(b, []).append(node)

    tpl_bytes: dict = {}
    shifts: dict = {}          # unit path -> the vector its mesh was moved by (see 9H.41)

    def template_for(role: str) -> Path:
        return templates[role] if templates else template

    if not templates:
        tpl = load_template(template)
        tpl_bytes[template] = tpl

    print('export   : %s (%d nodes)' % (glb.name, len(js['nodes'])))
    if cbb_families:
        print('collision: _cbb families -> %s' % ', '.join(sorted(cbb_families)))
    print('mesh up  : %s' % why)
    print('           -> vertices rotated %+d degrees about X into engine Z-up%s'
          % (deg, '' if deg else ' (already engine-space, no rotation)'))
    if force_none:
        print('physics  : FORCED none - every visual unit is collider-free; only level proxy '
              'records collide')
    if templates:
        print('physics  : by name, from the TEMPLATE each role points at (a trailer carries the'
              ' collider)')
        for role in PHYSICS_ROLES:
            tp = template_for(role)
            tb = tpl_bytes.get(tp) or load_template(tp)
            print('           %-9s -> %-44s %s' % (role, tp.name, physics_of(tb)))
    else:
        print('template : %s (%d bytes, %d mesh(es), trailer %d bytes, %s)'
              % (template.name, len(tpl), read_u32(tpl, 4), len(tpl) - unit_mesh_end(tpl),
                 physics_of(tpl)))
    if ignored:
        print('ignored  : %d node(s) whose name carries %s - no unit is built from them'
              % (len(ignored), '/'.join(repr(s) for s in IGNORE_NAME_SUBSTRINGS)))
    print()
    for base, nodes in sorted(groups.items()):
        role = 'none' if force_none else role_of(base, physics_by_base)
        # a per-kind override wins over the role's template (see --template)
        tp = Path(templates_by_base[base]) \
            if (not force_none and base in templates_by_base) else template_for(role)
        if tp not in tpl_bytes:
            tpl_bytes[tp] = load_template(tp)
        tpl = tpl_bytes[tp]
        tpl_meshes = read_u32(tpl, 4)   # the mesh count the trailer was serialized against
        # EVERY PRIMITIVE, not just the first.  A glTF mesh with N primitives is N material
        # groups over one surface (the stair's mesh is 2: 106 verts + 60 verts, two materials),
        # and the engine's unit model is one material group per mesh block - so dropping the
        # later primitives drops geometry the author authored.  They are merged into the block
        # with the mesh's first material name.
        # WHICH NODE SUPPLIES THE MESH.  The author's `LIB_` master when the kind has one (FINDINGS
        # 9H.43): the other nodes are Blender instances of it, so normally their mesh data is the
        # same - but when it is NOT (a stale copy, a one-off variant) the master is the shape the
        # author means, and this is said out loud instead of the first node silently winning.
        libs = [n for n in nodes if n.get('name', '')[:4].upper() == 'LIB_']
        if len(libs) > 1:
            print('%-16s    %d LIB_ node(s) for this kind (%s) - the first one supplies the mesh'
                  % ('', len(libs), ', '.join(n.get('name', '') for n in libs[:4])))
        src_node = libs[0] if libs else nodes[0]
        # THE MESH BLOCK NAMES THE GLB MATERIAL THE OBJECT WEARS (FINDINGS 9H.86).  Only custom
        # units came out magenta while the game's own drew fine, so the name in the mesh block is
        # what gets resolved - and this builder was writing 'm_<object name>', a label that is not
        # a resource.  The author's Blender materials carry the game's own names, so pass them
        # through and let the screening test say which resolve.
        glb_mat_name = None
        try:
            _prim = (js['meshes'][src_node['mesh']].get('primitives') or [{}])[0]
            _mi = _prim.get('material')
            if _mi is not None:
                glb_mat_name = (js.get('materials') or [])[_mi].get('name')
        except Exception:
            glb_mat_name = None
        src = js['meshes'][src_node['mesh']]
        # A UNIT IS ONE MESH, AND NOT EVERY NODE OF A KIND IS REALLY AN INSTANCE OF IT (2026-10-20).
        # Nodes that carry a DIFFERENT mesh than the one this unit is built from will be drawn with
        # this unit's geometry in game, at their own transform - so a variant with the same shape
        # but a moved origin (0..5.81 vs -2.9..2.9 is how it showed up) lands units away from where
        # Blender has it.  Nothing about the bytes says so; only a comparison of mesh indices does.
        others = [n for n in nodes if n['mesh'] != src_node['mesh']]
        if others:
            print('%-16s    WARNING: %d of %d node(s) use a DIFFERENT mesh than this unit is built'
                  ' from (%s vs %s) - they will be drawn as this unit, not as their own geometry'
                  % ('', len(others), len(nodes), ', '.join('mesh %s' % n['mesh'] for n in others[:3]),
                     'mesh %s' % src_node['mesh']))
        pos, nrm, uv, idx = [], [], [], []
        prim_sizes = []
        for prim in src['primitives']:
            p = accessor(js, bin0, prim['attributes']['POSITION'], 'VEC3')
            n = accessor(js, bin0, prim['attributes']['NORMAL'], 'VEC3') \
                if 'NORMAL' in prim['attributes'] else [(0.0, 0.0, 1.0)] * len(p)
            u = accessor(js, bin0, prim['attributes']['TEXCOORD_0'], 'VEC2') \
                if 'TEXCOORD_0' in prim['attributes'] else [(0.0, 0.0)] * len(p)
            i = [v[0] for v in accessor(js, bin0, prim['indices'], 'SCALAR')]
            off = len(pos)
            pos += [tuple(v) for v in p]
            nrm += [tuple(v) for v in n]
            uv += [tuple(v) for v in u]
            idx += [k + off for k in i]
            prim_sizes.append('%d+%d' % (len(p), len(i) // 3))
        mesh = {
            'name': mesh_material or glb_mat_name or ('m_%s' % base.lower().replace(' ', '_')),
            'positions': np.array(rotate_x(pos, deg), dtype=np.float32),
            'normals': np.array(rotate_x(nrm, deg), dtype=np.float32),
            'uvs': np.array(uv, dtype=np.float32),
            'indices': np.array(idx, dtype=np.int64),
        }
        # BOUNDING-BOX COLLIDER (FINDINGS 9H.114, route 1).  The collider is the template's
        # compiled hull times the PLACEMENT's scale, so a box of any size is arithmetic: the
        # record scale is the authored scale times M, and the mesh is pre-scaled by 1/M, so
        # one pre-scaled mesh serves every instance and the level still looks exactly like
        # Blender, whatever scale each instance carries.
        #
        # `_cbb` IS THE ONLY TRIGGER (author's convention, 2026-11-03): only a kind in a `_cbb`
        # family gets a box.  A configured box for an unmarked family is IGNORED, and a marked
        # kind with no configured box defaults to `auto`.  base_name() strips the marker from the
        # unit's identity, so the resource paths do not change.
        cbb = collision_family(base) in cbb_families or any(
            '_cbb' in n.get('name', '').lower() for n in nodes)
        box = collision_box
        if cbb and box is None:
            box = ('auto', None)
            print('%-16s    _cbb marker: bounding box auto' % '')
        elif box is not None and not cbb:
            print('%-16s    collision box IGNORED - no node of this kind carries _cbb (the '
                  'only collision trigger)' % '')
            box = None
        if box:
            try:
                ms, rs, hull, mext, desired, flat = collision_box_scales(
                    mesh['positions'], tpl, box, collision_template_size)
            except SystemExit as exc:
                print('%-16s    WARNING: collision box SKIPPED - %s' % ('', exc))
            else:
                if any(abs(v - 1.0) > 1e-9 for v in ms):
                    mesh['positions'] = mesh['positions'] * np.array(ms, dtype=np.float32)
                    inv = np.array([1.0 / v if abs(v) > 1e-9 else 1.0 for v in ms],
                                   dtype=np.float32)
                    mesh['normals'] = mesh['normals'] * inv
                    norms = np.linalg.norm(mesh['normals'], axis=1, keepdims=True)
                    mesh['normals'] = mesh['normals'] / np.maximum(norms, 1e-12)
                collision_scales[mapping[base]] = [round(float(v), 6) for v in rs]
                print('%-16s    collision box: %s -> desired (%.3f, %.3f, %.3f), template'
                      ' hull (%.3f, %.3f, %.3f)'
                      % ('', 'auto' if box[0] == 'auto' else 'authored',
                         desired[0], desired[1], desired[2],
                         hull[0], hull[1], hull[2]))
                print('%-16s    record scale = authored x (%.4f, %.4f, %.4f), mesh pre-scaled'
                      ' (%.4f, %.4f, %.4f)%s'
                      % ('', rs[0], rs[1], rs[2], ms[0], ms[1], ms[2],
                         ('  [flat %s: collider is the 0.025 skin]' %
                          '/'.join('xyz'[i] for i in flat)) if flat else ''))
        # PUT THE MESH WHERE THE TEMPLATE'S COLLIDER IS (9H.41).  The collider is anchored in the
        # UNIT'S own frame - it is compiled into the template and follows the placement, not the
        # mesh - so moving the mesh is the only way to make it land on our geometry.  The level
        # builder subtracts the same vector from every placement (--unit-offsets), which cancels
        # out: the level still looks exactly like Blender, and the collider now covers the mesh.
        shift = collider_shift(tpl, mesh['positions'], collision_z) if collider_shift_on \
            else [0.0, 0.0, 0.0]
        if max(abs(v) for v in shift) > 1e-4:
            mesh['positions'] = mesh['positions'] + np.array(shift, dtype=np.float32)
            shifts[mapping[base]] = shift
        if len(pos) > MAX_VERTS_PER_MESH:
            raise SystemExit(
                '%s: the mesh exports %d verts, over the %d a single mesh block may hold.\n'
                '  Sixteen-bit indices are what every one of the game\'s 1,242 shipped mesh blocks\n'
                '  uses and its largest mesh is 15,972 verts (FINDINGS 9H.39); writing 32-bit indices\n'
                '  instead is what corrupted the spiral road from about 42%% in.  Split this object in\n'
                '  Blender into pieces that each export well under the limit - each piece becomes its\n'
                '  own unit and placement, which is how the game\'s own content is built.  Watch the\n'
                '  count this tool prints: the exporter inflates it, so compare this number with what\n'
                '  Blender shows rather than trusting Blender\'s vertex counter.'
                % (base, len(pos), MAX_VERTS_PER_MESH))
        generated = encode_unit([mesh])
        try:
            unit, _tpl_meshes, written = splice_into_template(
                generated, tpl, allow_duplicate=duplicate_meshes)
        except ValueError as exc:
            raise SystemExit('%s: %s' % (base, exc))
        unit_path = mapping[base]
        fname = out_dir / (unit_path.replace('/', '_') + '.unit')
        # THE BLOB EDIT (FINDINGS 9H.46): the spliced template's collider, rewritten in place.  The
        # config asks for it per kind (--collider-edit=BASE=scale:0.5,type:4) and the blob keeps its
        # length, so this cannot disturb the trailer the strip: route proved fragile.
        ops = collider_edits.get(base) or collider_edits.get(base_name(base))
        if ops:
            before = len(unit)
            unit = apply_collider_edits(unit, ops)
            assert len(unit) == before, 'a collider edit changed the unit length'
            print('%-16s    collider: %s  (blob edited in place, unit still %d B)'
                  % (base, ', '.join('%s=%s' % kv for kv in sorted(ops.items())), len(unit)))
        bind = bind_material.get(base) or bind_material.get(base_name(base))
        if bind:
            # THE FOOTER IS THE BINDING, exactly as in the crane's WORKING unit - whose last 32 bytes
            # are `01 00 00 00 | len | "materials/m_crane_custom"`.  Our walkable template keeps a
            # different footer SHAPE (06 00 00 00 | 07 00 00 00 | 12 zeros | u64 | 8 zeros), so the
            # equivalent lever for it is the u64 at [-16:-8] - and it must name a `materials/<name>`
            # resource, which is the form the crane's material lives at (FINDINGS 9H.87).
            blob = bytearray(unit)
            old_hash = struct.unpack_from('<Q', blob, len(blob) - 16)[0]
            new_hash = murmur_hash64(bind)
            struct.pack_into('<Q', blob, len(blob) - 16, new_hash)
            unit = bytes(blob)
            assert struct.unpack_from('<Q', unit, len(unit) - 16)[0] == new_hash
            print('%-16s    footer material hash: 0x%016x -> 0x%016x  (%s)'
                  % (base, old_hash, new_hash, bind))
        fname.write_bytes(unit)
        print('%-16s -> %-44s %2d placement(s)  %d verts  %d tris  %d bytes  '
              '(%d mesh block(s), %d primitive(s): %s)'
              % (base, unit_path, len(nodes), len(pos), len(idx) // 3, len(unit), written,
                 len(prim_sizes), ' '.join(prim_sizes)))
        print('%-16s    mesh from %s%s'
              % ('', src_node.get('name', ''), '  (the LIB_ master)' if libs else ''))
        csh = shifts.get(mapping[base])
        if csh is not None:
            print('%-16s    collider shift (%+.2f, %+.2f, %+.2f): the template\'s collider sits on'
                  ' ITS mesh box (FINDINGS 9H.41), so the mesh is moved onto it and the placement'
                  ' is moved back by the same vector - nothing visible moves.'
                  % ('', csh[0], csh[1], csh[2]))
        if len(pos) > 15972:
            print('%-16s    %d verts is larger than any mesh the game ships (15,972) - fine, but it\n'
                  '%-16s    is %d%% of the 65,535 block limit, where 32-bit indices start'
                  % ('', len(pos), '', 100 * len(pos) // MAX_VERTS_PER_MESH))
        print('%-16s    role %-9s  %s  <- read back from the built file'
              % ('', role, physics_of(unit)))
    if shifts and offsets_out is None:
        print('WARNING: %d unit kind(s) had their mesh moved onto their template\'s collider, but'
              ' --offsets was not given - the level builder cannot move the placements back, so the'
              ' level would sit displaced by those vectors.  Pass --offsets=<file>;'
              ' build_level_mod.py does.' % len(shifts))
    if offsets_out is not None:
        old = json.loads(offsets_out.read_text()) if offsets_out.exists() else {}
        units_map = (old.get('units') or {}) if isinstance(old, dict) else {}
        bases_map = (old.get('bases') or {}) if isinstance(old, dict) else {}
        for base_, path_ in mapping.items():
            d = shifts.get(path_)
            if d is None:
                continue
            units_map[path_] = [round(float(v), 6) for v in d]
            bases_map[base_] = [round(float(v), 6) for v in d]
        offsets_out.parent.mkdir(parents=True, exist_ok=True)
        offsets_out.write_text(json.dumps({
            '_comment': 'FINDINGS 9H.41.  The vector build_own_units.py moved a unit\'s mesh by, in '
                        'the unit\'s own frame (x and y only).  "units" is keyed by the unit PATH - '
                        'level_from_glb.py subtracts it, rotated and scaled into the record\'s '
                        'frame, from every placement of that unit - and "bases" by the GLB node '
                        'base name, which is what the offline checkers key on.',
            'units': dict(sorted(units_map.items())),
            'bases': dict(sorted(bases_map.items())),
        }, indent=2) + '\n')
        print()
        print('collider offsets: %s (%d unit kind(s), %d from this run)'
              % (offsets_out, len(units_map), len(shifts)))
    # THE BBOX COLLISION RECORD FACTORS (FINDINGS 9H.114).  A unit's collider is the template's
    # hull times the PLACEMENT's scale; build_level_mod.py passes this file to level_from_glb.py,
    # which MULTIPLIES every placement's authored scale by the factor here.  The mesh was
    # pre-scaled by 1/M at the same time, so the visible level does not move and every instance
    # (whatever its authored scale) keeps its size while the collider becomes the box wanted.
    if collision_scales_out is not None:
        old = json.loads(collision_scales_out.read_text()) if collision_scales_out.exists() else {}
        units_map = (old.get('units') or {}) if isinstance(old, dict) else {}
        bases_map = (old.get('bases') or {}) if isinstance(old, dict) else {}
        for base_, path_ in mapping.items():
            rs = collision_scales.get(path_)
            if rs is None:
                continue
            units_map[path_] = rs
            bases_map[base_] = rs
        collision_scales_out.parent.mkdir(parents=True, exist_ok=True)
        collision_scales_out.write_text(json.dumps({
            '_comment': 'FINDINGS 9H.114.  The record-scale MULTIPLIER a bounding-box collider '
                        'needs: half_extents = template_hull/2 * (authored_scale * M) + 0.025. '
                        'The unit mesh was pre-scaled by 1/M, so level_from_glb.py MULTIPLIES '
                        'each placement\'s authored scale by M and the visible level does not '
                        'move.  "units" is keyed by unit PATH.',
            'units': dict(sorted(units_map.items())),
            'bases': dict(sorted(bases_map.items())),
        }, indent=2) + '\n')
        print('collision factors: %s (%d unit kind(s), %d from this run)'
              % (collision_scales_out, len(units_map), len(collision_scales)))
    print()
    print('unit paths (hash these into the level):')
    for base, path in sorted(mapping.items()):
        print('   %-16s %s' % (base, path))
    return 0


if __name__ == '__main__':
    sys.exit(main())
