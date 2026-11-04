#!/usr/bin/env python3
"""Read a .unit's physics trailer and say what collision it actually carries.

WHY.  A unit's collider is not its render mesh - it is compiled into the trailer, and
every splice copies it from the template (FINDINGS 9H.19/9H.31/9H.47).  Two older
readings of that trailer were off by eight bytes, which is why blob edits appeared to do
nothing in game: the physics byte array is the trailer's SECOND section, so its length
sits at trailer+4 and its bytes start at trailer+8, not trailer+16 (FUN_00422760's call
order, decompiled 2026-11-02 - see FINDINGS 9H.114).

WHAT THIS PRINTS
  * the render mesh bbox - equal to the collider for the 8x8 floor templates, but larger
    than the compressed collision hull for the pillar (measured, FINDINGS 9H.47/9H.48);
  * the physics byte blob with the CORRECT offset, its 8-byte preamble and its int16 body;
  * the actor table that follows it (count + 20-byte entries with their u32 sub-arrays);
  * every thin hash in the trailer that names a known actor / material / shape template.
    A thin hash is murmur64(name, 0) >> 32; the floor templates carry
    `static` + `default` + `floor`, the pillar `static` + `stone` + `wall`.

WHAT IT DOES NOT CLAIM.  How the blob's int16 body encodes geometry is still open.  The
measured collider (ActorProbe, FINDINGS 9H.47) is

      half_extents = template_mesh_bbox_extents / 2 * placement_scale + 0.025

and this tool prints that estimate next to the bytes, so a test can confirm or refute it.

Usage:
  python3 unit_physics.py <unit> [<unit> ...]
  python3 unit_physics.py <unit> --json
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from glb_to_template_unit import unit_mesh_end, read_u32     # noqa: E402

# The measured skin the engine adds to a fitted box (FINDINGS 9H.46).
SKIN = 0.025

# murmur64A(name, 0) >> 32 - the 32-bit "thin hash" the engine stores in compiled data.
# Names proven by matching global.physics_properties and the shipped unit trailers.
KNOWN_NAMES = (
    'default', 'static', 'dynamic', 'keyframed', 'keyframed_no_collision',
    'floor', 'wall', 'prop', 'debris', 'water', 'damageable', 'no_collision',
    'ice', 'wood', 'stone', 'metal',
    'player_local', 'level_bound_mover', 'floor_only', 'damageable_only',
    'damageable_disabled', 'damageable_and_wall', 'wall_and_floor', 'spawn_test',
    'surface_effect', 'vision_world', 'damage',
    'human_collision', 'pickup', 'pickup_interact_collision_shape',
    'convex_computed', 'box', 'sphere', 'capsule', 'mesh', 'blocker', 'slope',
    'ignore',
)


def murmur64a(name: str, seed: int = 0) -> int:
    """MurmurHash64A, as the engine and the resource catalogue use it."""
    data = name.encode('utf-8')
    m = 0xc6a4a7935bd1e995
    r = 47
    mask = 0xFFFFFFFFFFFFFFFF
    h = (seed ^ (len(data) * m)) & mask
    for i in range(len(data) // 8):
        k = struct.unpack_from('<Q', data, i * 8)[0]
        k = (k * m) & mask
        k ^= k >> r
        k = (k * m) & mask
        h ^= k
        h = (h * m) & mask
    tail = data[len(data) // 8 * 8:]
    for i, b in enumerate(tail):
        h ^= b << (8 * i)
    if tail:
        h = (h * m) & mask
    h ^= h >> r
    h = (h * m) & mask
    h ^= h >> r
    return h


def thin_hash(name: str) -> int:
    return (murmur64a(name) >> 32) & 0xFFFFFFFF


def first_mesh_bbox(data: bytes):
    """(min xyz, max xyz) of the unit's first mesh block - a splice's collider box.

    The body is [sig][mesh_count] then, per mesh, vbuf | 8 | vcount/stride/elements |
    elements | 12 | index count/size | indices | shapes | 28-byte bbox tail | materials
    (FINDINGS 9H.31 and glb_to_template_unit.unit_mesh_end).
    """
    if read_u32(data, 0) != 0x00010090 or read_u32(data, 4) < 1:
        raise ValueError('not a unit with a mesh block')
    off = 8
    off += 4 + read_u32(data, off)              # vertex buffer size + bytes
    off += 8
    element_count = read_u32(data, off + 8)
    off += 12 + element_count * 17 + 12
    off += 8 + read_u32(data, off + 4)          # index count/size + indices
    off += 4 + read_u32(data, off) * 16         # shapes
    tail = struct.unpack_from('<7i', data, off)
    lo = [struct.unpack_from('<f', data, off + i * 4)[0] for i in range(3)]
    hi = [struct.unpack_from('<f', data, off + 12 + i * 4)[0] for i in range(3)]
    return lo, hi, tail


def parse_trailer(data: bytes) -> dict:
    """The trailer map from FUN_00422760's call order (see FINDINGS 9H.114).

    section 1  u32 count + elements          (empty on a floor)
    section 2  u32 size + size bytes          <- THE PHYSICS BLOB (starts at +8)
    section 3  u32 count + 20-byte entries    <- the actor table, each with a u32 array
    ...
    """
    end = unit_mesh_end(data)
    tr = data[end:]
    out = {'trailer_size': len(tr), 'mesh_end': end}
    if len(tr) < 8:
        raise ValueError('no trailer')
    out['section1_count'] = read_u32(tr, 0)
    size = read_u32(tr, 4)
    if 8 + size > len(tr):
        raise ValueError('trailer claims %d blob bytes, has %d' % (size, len(tr) - 8))
    blob = tr[8:8 + size]
    out['blob_size'] = size
    out['blob_offset'] = 8
    out['blob'] = blob
    if len(blob) >= 8:
        out['blob_zero'], out['blob_count'] = struct.unpack_from('<II', blob, 0)
    if len(blob) >= 24:
        fmt, bsize, z1, a, b = struct.unpack_from('<fIIHH', blob, 8)
        out['blob_header'] = {'format': fmt, 'size': bsize, 'zero': z1,
                              'u16_a': a, 'u16_b': b}
    out['blob_words'] = list(struct.unpack('<%dh' % (len(blob) // 2), blob))

    # section 3: actor table (count, then u32 inline + u32 subcount + subcount*u32)
    off = 8 + size
    actors = []
    try:
        count = read_u32(tr, off)
        off += 4
        for _ in range(count):
            inline = read_u32(tr, off)
            sub = read_u32(tr, off + 4)
            values = list(struct.unpack_from('<%dI' % sub, tr, off + 8))
            actors.append({'inline': inline, 'values': values})
            off += 8 + sub * 4
        out['actor_table'] = actors
        out['after_actor_table'] = off
    except struct.error:
        out['actor_table'] = None
    return out


def parse_trailer_sections(data: bytes) -> dict:
    """Read the trailer AFTER the 20-byte actor table.

    `unit_physics.parse_trailer` stopped at the 20-byte table.  The real trailer continues
    (FINDINGS 9H.126 / 9H.136):

        u32 node_transform_count, node_transform_count * 0x80 bytes
        u32 actor_object_count,   actor_object_count * 0x14 serialized 0x48 objects
        actor hash table (resolved `static`/`default`/... values)

    The 0x48 bytes are the runtime object allocation; the serialized stream is 0x14 bytes
    (five u32), and its two indices resolve through the following table.  A unit with a
    zero-size blob and a zero-entry 20-byte table can still have one actor object; that is
    the actual collider actor, not an engine fallback.
    """
    tr = parse_trailer(data)
    trb = data[unit_mesh_end(data):]
    # parse_trailer already moved to the end of the 20-byte table.
    off = tr.get('after_actor_table')
    if off is None:
        return {}
    out = {'node_transform_offset': off}
    node_count = struct.unpack_from('<I', trb, off)[0]
    out['node_transform_count'] = node_count
    # The node-transform record is not exactly 0x80 serialized.  Locate the actor-object
    # stream by its stable first word (0x04a02088) and read the count immediately before it;
    # require the hash table after the objects to contain a known actor/shape hash.
    start = off + 4
    object_off = None
    object_count = None
    for cand in range(start + 4, len(trb) - 0x14):
        count = struct.unpack_from('<I', trb, cand - 4)[0]
        if not 1 <= count <= 64:
            continue
        table_off = cand + count * 0x14
        if table_off + 4 > len(trb):
            continue
        names = {n for _o, n, _v in thin_hashes_in(trb[table_off:table_off + 256])}
        if 'static' in names and names & {'default', 'floor', 'wall', 'stone',
                                          'damageable', 'ignore', 'no_collision'}:
            object_off, object_count = cand, count
            break
    if object_off is None:
        # fallback to the old fixed-size assumption, but mark it
        object_off = start + node_count * 0x80
        out['actor_object_offset_guess'] = True
        object_count = struct.unpack_from('<I', trb, object_off)[0]
        object_off += 4
    out['actor_object_offset'] = object_off
    out['actor_object_count'] = object_count
    objects = []
    for _ in range(object_count):
        if object_off + 0x14 > len(trb):
            break
        words = list(struct.unpack_from('<5I', trb, object_off))
        objects.append(words)
        object_off += 0x14
    out['actor_objects'] = objects
    out['actor_hash_table_offset'] = object_off
    table = trb[object_off:]
    out['actor_hash_table_thin_hashes'] = [
        {'offset': o, 'name': n, 'value': '0x%08x' % v}
        for o, n, v in thin_hashes_in(table)
    ]
    out['actor_hash_table_hex'] = table[:96].hex()
    return out


def thin_hashes_in(blob: bytes):
    hits = []
    for off in range(0, len(blob) - 3):
        v = struct.unpack_from('<I', blob, off)[0]
        name = THIN_TO_NAME.get(v)
        if name is not None:
            hits.append((off, name, v))
    return hits

THIN_TO_NAME = {thin_hash(n): n for n in KNOWN_NAMES}


def report(path: Path) -> dict:
    data = path.read_bytes()
    tr = parse_trailer(data)
    lo, hi, bbox_tail = first_mesh_bbox(data)
    ext = [hi[i] - lo[i] for i in range(3)]
    return {
        'unit': str(path),
        'file_size': len(data),
        'mesh_count': read_u32(data, 4),
        'template_bbox_min': lo,
        'template_bbox_max': hi,
        'template_bbox_tail': bbox_tail,
        'template_extents': ext,
        'render_mesh_half_extents_scale1': [e / 2.0 + SKIN for e in ext],
        'blob_body_offset': 24,
        'trailer_size': tr['trailer_size'],
        'section1_count': tr['section1_count'],
        'blob_offset': tr['blob_offset'],
        'blob_size': tr['blob_size'],
        'blob_count': tr.get('blob_count'),
        'blob_header': tr.get('blob_header'),
        'actor_table': tr.get('actor_table'),
        'trailer_sections': parse_trailer_sections(data),
        'thin_hashes': thin_hashes_in(data[unit_mesh_end(data):]),
        'blob_words': tr['blob_words'],
    }


def print_report(r: dict):
    print('=' * 78)
    print(r['unit'])
    print('  file %d B, %d mesh block(s)' % (r['file_size'], r['mesh_count']))
    lo, hi, ext = r['template_bbox_min'], r['template_bbox_max'], r['template_extents']
    print('  template mesh bbox : (%.4g, %.4g, %.4g) -> (%.4g, %.4g, %.4g)'
          % (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]))
    print('  template extents   : %.4g x %.4g x %.4g' % tuple(ext))
    print('  render-mesh half   : (%.4g, %.4g, %.4g) at placement scale 1'
          % tuple(r['render_mesh_half_extents_scale1']))
    print('                       exact for the 8x8 floor templates (measured 4.025, 4.025,')
    print('                       0.025); the pillar measures 0.679 x 0.760 x 2.92, so the')
    print('                       real box is the COMPILED HULL, not the render mesh.')
    print('  trailer %d B; section1 count %d; physics blob %d B at trailer+%d'
          % (r['trailer_size'], r['section1_count'], r['blob_size'], r['blob_offset']))
    print('  blob count word %s (the actor/shape count the old +16 reading missed)'
          % r['blob_count'])
    if r['blob_header']:
        h = r['blob_header']
        print('  blob preamble     : format %.6f, size %d, zero %d, u16 %d/%d'
              % (h['format'], h['size'], h['zero'], h['u16_a'], h['u16_b']))
    print('  blob int16 words  : %s' % ' '.join('%d' % w for w in r['blob_words'][:28]))
    if r['actor_table'] is not None:
        print('  actor table       : %d entr%s' % (
            len(r['actor_table']), 'y' if len(r['actor_table']) == 1 else 'ies'))
        for i, a in enumerate(r['actor_table']):
            print('      [%d] inline %d, values %s' % (i, a['inline'], a['values']))
    ts = r.get('trailer_sections') or {}
    if ts:
        print('  node transforms   : %s at +0x%x'
              % (ts.get('node_transform_count'), ts.get('node_transform_offset', 0)))
        print('  actor objects     : %s at +0x%x'
              % (ts.get('actor_object_count'), ts.get('actor_object_offset', 0)))
        for i, obj in enumerate(ts.get('actor_objects') or []):
            print('      [%d] stream %s' % (i, ' '.join('0x%08x' % w for w in obj)))
        th = ts.get('actor_hash_table_thin_hashes') or []
        if th:
            print('      table hashes  : %s'
                  % ', '.join('%s@+0x%x' % (h['name'], h['offset']) for h in th))
        print('      table bytes   : %s' % ts.get('actor_hash_table_hex', '')[:64])
    if r['thin_hashes']:
        print('  named thin hashes in trailer:')
        for off, name, v in r['thin_hashes']:
            print('      +0x%04x  %-18s 0x%08x' % (off, name, v))
    else:
        print('  named thin hashes in trailer: none recognised')
    print('  NOTE: the int16 body is not decoded yet.  The real collider is the compiled')
    print('        hull; for the 8x8 floors it equals the render mesh bbox, for the pillar it')
    print('        is compressed (measured 0.679 x 0.760 x 2.92 vs mesh 1.01 x 1.09 x 3.02).')


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('units', nargs='+', type=Path)
    ap.add_argument('--json', action='store_true', help='machine-readable output')
    args = ap.parse_args()
    reports = [report(p) for p in args.units]
    if args.json:
        json.dump(reports, sys.stdout, indent=2)
        print()
    else:
        for r in reports:
            print_report(r)


if __name__ == '__main__':
    main()

