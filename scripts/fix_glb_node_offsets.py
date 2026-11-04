#!/usr/bin/env python3
"""Shift matching GLB node translations by an offset given in BLENDER axes (idempotent).

    python3 scripts/fix_glb_node_offsets.py <file.glb> \
        --match caverock_wall_low_2c.001 --mirror --west \
        --offset -0.3252,-4.0,0.0

Why: the exporter's `realize_mirrors` writes a mirror node at the MIRROR of the object origin.
For a wall whose native unit origin is not at the author's object origin, the mirrored side lands
a fixed distance off (the low wall: -4.0 Blender Y / -0.3252 X).  Moving those nodes is the proven
correction; this applies it to the GLB itself, so the level builder reads the corrected positions
with the exporter's original mirror transform.

Blender axes in, glTF axes out.  A Blender offset (dx, dy, dz) is written to the glTF node
translation as (dx, dz, -dy) because the export is Y-up (Blender +Y north -> glTF -Z).

IDEMPOTENT: the spec is recorded in the GLB's top-level `extras` (`_glb_offsets`) and a re-run with
the same spec is a no-op.  A fresh export from Blender drops that marker, so the build can run this
after every export.

Selection: `--match` is a substring of the node name; `--mirror` keeps nodes whose name contains
`_mirror` or whose extras carry `gauntlet_mirror`/`gauntlet_mirror_of`; `--west` keeps nodes whose
current glTF x is negative (the reflected half of the piece).  Only nodes with a mesh are moved
(the mesh-less instance hosts do not render).
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

MAGIC = 0x46546C67
JSON_TYPE = 0x4E4F534A
BIN_TYPE = 0x004E4942


def read_glb(path: Path):
    raw = path.read_bytes()
    magic, version, total = struct.unpack_from('<III', raw, 0)
    if magic != MAGIC or version != 2:
        raise SystemExit('%s is not a glTF 2.0 GLB' % path)
    off, js, bin0 = 12, None, b''
    while off < total:
        clen, ctype = struct.unpack_from('<II', raw, off)
        data = raw[off + 8:off + 8 + clen]
        if ctype == JSON_TYPE:
            js = json.loads(data.decode('utf-8'))
        elif ctype == BIN_TYPE and not bin0:
            bin0 = data
        off += 8 + clen + ((-clen) % 4)
    if js is None:
        raise SystemExit('%s has no JSON chunk' % path)
    return js, bin0


def write_glb(path: Path, js: dict, bin0: bytes) -> None:
    json_bytes = json.dumps(js, separators=(',', ':')).encode('utf-8')
    json_bytes += b' ' * ((-len(json_bytes)) % 4)
    chunks = [struct.pack('<II', len(json_bytes), JSON_TYPE) + json_bytes]
    if bin0:
        bin_padded = bin0 + b'\x00' * ((-len(bin0)) % 4)
        chunks.append(struct.pack('<II', len(bin0), BIN_TYPE) + bin_padded)
    body = b''.join(chunks)
    header = struct.pack('<III', MAGIC, 2, 12 + len(body))
    path.write_bytes(header + body)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('glb', type=Path)
    ap.add_argument('--match', required=True,
                    help='substring of the node name to select')
    ap.add_argument('--offset', required=True, metavar='DX,DY,DZ',
                    help='offset in BLENDER axes (x east, y north, z up)')
    ap.add_argument('--mirror', action='store_true',
                    help='only nodes with _mirror in the name or mirror extras')
    ap.add_argument('--west', action='store_true',
                    help='only nodes whose current glTF x is negative')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    try:
        bx, by, bz = (float(v) for v in args.offset.split(','))
    except ValueError:
        raise SystemExit('--offset wants DX,DY,DZ in Blender axes')

    js, bin0 = read_glb(args.glb)
    # NORMALISE THE SIGNATURE.  The manual CLI string and the build's `%.6f` formatting are the
    # same offset but not the same text; an exact-string marker let the build apply a second time
    # (the double shift).  Store the parsed floats at a fixed precision instead.
    sig_offset = ','.join('%.6f' % v for v in (bx, by, bz))
    signature = '%s|offset=%s|mirror=%s|west=%s' % (
        args.match, sig_offset, args.mirror, args.west)
    extras = js.setdefault('extras', {})
    applied = extras.setdefault('_glb_offsets', [])
    if signature in applied:
        print('[glb-offset] already applied: %s' % signature)
        return 0

    # BLENDER (x, y, z) -> glTF (x, y_up=z, z_north=-y)
    gx, gy, gz = bx, bz, -by
    moved = []
    for node in js.get('nodes', []):
        if 'mesh' not in node:
            continue
        name = str(node.get('name', ''))
        if args.match.lower() not in name.lower():
            continue
        ex = node.get('extras') or {}
        if args.mirror and not ('_mirror' in name.lower()
                                or ex.get('gauntlet_mirror')
                                or ex.get('gauntlet_mirror_of')):
            continue
        t = node.get('translation')
        if not t:
            continue
        if args.west and float(t[0]) >= 0.0:
            continue
        node['translation'] = [float(t[0]) + gx, float(t[1]) + gy, float(t[2]) + gz]
        moved.append(name)

    if not moved:
        print('[glb-offset] WARNING: no node matched %s (mirror=%s west=%s)'
              % (args.match, args.mirror, args.west))
        return 1
    applied.append(signature)
    print('[glb-offset] moved %d node(s) by Blender (%+.4f, %+.4f, %+.4f) '
          '(glTF %+.4f, %+.4f, %+.4f):' % (len(moved), bx, by, bz, gx, gy, gz))
    for name in moved[:12]:
        print('[glb-offset]   %s' % name)
    if len(moved) > 12:
        print('[glb-offset]   ... and %d more' % (len(moved) - 12))
    if args.dry_run:
        print('[glb-offset] dry run - not written')
        return 0
    write_glb(args.glb, js, bin0)
    print('[glb-offset] wrote %s' % args.glb)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
