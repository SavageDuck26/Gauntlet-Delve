#!/usr/bin/env python3
"""Catalogue every .unit's collision payload from its bytes - no guesswork.

A .unit's collision is in its trailer, not its render mesh:

    trailer+0     section 1: count + elements (skeleton/animation; 0 = static)
    trailer+4     section 2: blob size
    trailer+8     section 2: the physics blob (opaque to the author; see 9H.49)
    trailer+8+sz  section 3: actor count + actor entries (inline, subcount, u32 values)
    ...           data/nav/footer (thin hashes: properties/material/nav)

The mesh block's 16-byte "shape" entries are SUBMESHES (material/index ranges),
not colliders - the format is documented in FINDINGS 9H.31.  This tool prints the
real trailer fields plus those submesh ranges, and marks the int16 blob body as
OPEN instead of inventing a shape for it.

Usage:
  python3 scripts/physics_catalogue.py 'scripts/.unit orig' scripts/arena_mod/units \
      --out Data/physics_catalogue.json
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from glb_to_template_unit import read_u32, unit_mesh_end       # noqa: E402
from unit_physics import (first_mesh_bbox, parse_trailer, parse_trailer_sections,  # noqa: E402
                          thin_hashes_in)

ROOT = HERE.parent


def load_names() -> dict:
    """hash -> unit path, from the repo's known-name tables when present."""
    names = {}
    for p in (ROOT / 'Data' / 'hash_database.json',):
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text())
        except Exception:
            continue
        if isinstance(raw, dict):
            for h, name in raw.items():
                if isinstance(name, str):
                    names[str(h).lower().replace('0x', '')] = name
    return names


def mesh_blocks(data: bytes) -> list:
    """Decode every mesh block's submesh ranges, bbox and material names."""
    n = read_u32(data, 4)
    off = 8
    blocks = []
    for mi in range(n):
        vbuf = read_u32(data, off)
        start = off + 4
        off = start + vbuf + 8
        vcount = read_u32(data, off)
        stride = read_u32(data, off + 4)
        elem = read_u32(data, off + 8)
        off += 12 + elem * 17 + 12
        index_count = read_u32(data, off)
        index_size = read_u32(data, off + 4)
        off += 8 + index_size
        shape_count = read_u32(data, off)
        shapes = []
        for si in range(shape_count):
            mat, ioff, icount, sid = struct.unpack_from('<4I', data, off + 4 + si * 16)
            shapes.append({'material_index': mat, 'index_offset': ioff,
                           'index_count': icount, 'shape_index': sid})
        off += 4 + shape_count * 16
        lo = [struct.unpack_from('<f', data, off + i * 4)[0] for i in range(3)]
        hi = [struct.unpack_from('<f', data, off + 12 + i * 4)[0] for i in range(3)]
        off += 28
        material_count = read_u32(data, off)
        off += 4
        materials = []
        for _ in range(material_count):
            ln = read_u32(data, off)
            off += 4
            materials.append(data[off:off + ln].decode('utf-8', 'replace'))
            off += ln
        blocks.append({
            'mesh_index': mi,
            'vertex_count': vcount,
            'vertex_stride': stride,
            'index_count': index_count,
            'submeshes': shapes,
            'bbox_min': lo,
            'bbox_max': hi,
            'materials': materials,
        })
    return blocks
def catalogue_unit(path: Path, names: dict) -> dict:
    data = path.read_bytes()
    tr = parse_trailer(data)
    lo, hi, _tail = first_mesh_bbox(data)
    ext = [hi[i] - lo[i] for i in range(3)]
    thin = thin_hashes_in(data[unit_mesh_end(data):])
    key = path.stem.replace('0x', '').lower()
    header = tr.get('blob_header') or {}
    words = tr.get('blob_words') or []
    actors = tr.get('actor_table') or []
    return {
        'file': str(path),
        'name': names.get(key),
        'hash': key,
        'file_size': len(data),
        'mesh_blocks': mesh_blocks(data),
        'trailer': {
            'section1_count': tr['section1_count'],
            'blob_offset': tr['blob_offset'],
            'blob_size': tr['blob_size'],
            'blob_format': header.get('format'),
            'blob_header_size': header.get('size'),
            'blob_header_zero': header.get('zero'),
            'blob_u16': [header.get('u16_a'), header.get('u16_b')],
            'blob_count': tr.get('blob_count'),
            'blob_tail_words': words[-8:] if words else [],
            'blob_words_all': words if len(words) <= 64 else None,
            'actor_table': actors,
            'actor_count': len(actors),
            'thin_hashes': [{'offset': off, 'name': name, 'value': '0x%08x' % v}
                            for off, name, v in thin],
        },
        'render_bbox': {'min': lo, 'max': hi, 'extents': ext},
        'box_collider_half_scale1': [e / 2.0 + 0.025 for e in ext],
        'trailer_sections': parse_trailer_sections(data),
        'blob_semantics': 'OPEN: int16 body not decoded; 9H.49 says the template box sizes it',
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('dirs', nargs='+', type=Path)
    ap.add_argument('--out', type=Path, default=ROOT / 'Data' / 'physics_catalogue.json')
    args = ap.parse_args()
    names = load_names()
    rows = []
    for d in args.dirs:
        for p in sorted(d.glob('*.unit')):
            try:
                rows.append(catalogue_unit(p, names))
            except Exception as exc:                           # noqa: BLE001
                print('SKIP %s: %s' % (p, exc), file=sys.stderr)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rows, indent=2) + '\n')
    print('%-52s %5s %5s %5s %-22s %s'
          % ('unit', 'blob', 'count', 'actor', 'properties/material/nav', 'hull half'))
    for r in rows:
        t = r['trailer']
        thin = ','.join(h['name'] for h in t['thin_hashes'])
        half = r['box_collider_half_scale1']
        print('%-52s %5d %5s %5d %-22s %.3f x %.3f x %.3f'
              % ((r['name'] or r['hash'])[-52:], t['blob_size'], str(t['blob_count']),
                 t['actor_count'], thin[:22], half[0], half[1], half[2]))
    print('\n%d unit(s) -> %s' % (len(rows), args.out))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

