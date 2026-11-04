#!/usr/bin/env python3
"""Replace a compiled unit's trailer while keeping its body mesh.

This is for an explicit own_unit that the GLB expansion does NOT regenerate:
`Elevator Chains` has no LIB_ master in the current scene, so its source unit is
stale unless we replace the trailer ourselves.  The body mesh is preserved
byte-for-byte; only the trailer (physics/actor table/footer) changes.

Usage:
  python3 scripts/rewrap_unit_trailer.py <source.unit> <template.unit> <output.unit>
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from glb_to_template_unit import unit_mesh_end, read_u32   # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('source', type=Path)
    ap.add_argument('template', type=Path)
    ap.add_argument('output', type=Path)
    args = ap.parse_args()
    source = args.source.read_bytes()
    template = args.template.read_bytes()
    if read_u32(source, 0) != 0x00010090 or read_u32(template, 0) != 0x00010090:
        print('not a unit')
        return 1
    sm, tm = read_u32(source, 4), read_u32(template, 4)
    if sm != tm:
        print('mesh counts differ: source %d template %d' % (sm, tm))
        print('  this tool only preserves a body whose mesh count matches the trailer')
        return 1
    body = source[:unit_mesh_end(source)]
    trailer = template[unit_mesh_end(template):]
    if len(trailer) >= 4:
        sec1 = read_u32(trailer, 0)
        if sec1 != 0:
            print('template %s has trailer section-1 count %d (skeleton/animation)' %
                  (args.template.name, sec1))
            print('  a custom static body has no skeleton; this would take the animation-blender')
            print('  path and can crash level load at 0x28452E (FINDINGS 9H.131)')
            return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(body + trailer)
    print('%s (%d B, %d mesh) + %s trailer (%d B) -> %s (%d B)'
          % (args.source.name, len(source), sm, args.template.name, len(trailer),
             args.output.name, len(body) + len(trailer)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
