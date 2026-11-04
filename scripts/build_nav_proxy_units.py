#!/usr/bin/env python3
"""Build NORMAL custom collision proxies from native, non-editor templates.

This is the safe alternative to shipping `gameobjects/level_editor/invisible_walkable`
and `unwalkable`: those are editor authoring resources and crash the normal unit
material/activation path (FINDINGS 9H.125).  A normal unit body with a resident
material and a native floor/box trailer is the supported shape.

The output is a pair of .unit files, not a level.  It does NOT give arbitrary mesh
faces: the collision is still the template's compiled trailer.  It exists so NAV can
be re-enabled with a valid unit resource while the collision-blob writer is researched.

Usage:
  python3 scripts/build_nav_proxy_units.py [--out DIR]
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gltf_to_unit import encode_unit                       # noqa: E402
from glb_to_template_unit import splice_into_template      # noqa: E402

ROOT = HERE.parent
UNIT_ORIG = ROOT / 'scripts' / '.unit orig'
DEFAULT_OUT = ROOT / 'scripts' / 'arena_mod' / 'units'

# Normal templates.  Both have one mesh block and a normal material binding.
FLOOR_TEMPLATE = UNIT_ORIG / '0xea19fa9b9a9dc86a.unit'   # caverock_floor_4c_4c
BOX_TEMPLATE = UNIT_ORIG / '0x71a65a5ff7ddc7e9.unit'     # props/d01_caves/plank_thick

# Editor templates: their trailers are the exact 8x8 plane / 1x1 box NAV needs.
# The BODY is normal (resident material); this is the 9H.125 control.
#
# The export tree is NOT written down: by convention it is a SIBLING checkout of this
# repo (that is where the level exporter writes its named/ tree).  GAUNTLET_EXPORT points
# at one somewhere else.  Same rule as check_mod_sources.py; never hardcode a home path.
EXPORT_ROOTS = (
    ROOT / 'Gauntlet-Export',
    ROOT.parent / 'Gauntlet-Export',      # sibling of this repo
)
_export_override = os.environ.get('GAUNTLET_EXPORT')
if _export_override:
    EXPORT_ROOTS = (Path(_export_override).expanduser(),) + EXPORT_ROOTS
EXPORT_ROOT = next((p for p in EXPORT_ROOTS if p.is_dir()), EXPORT_ROOTS[-1])

EDITOR_WALKABLE_TEMPLATE = (
    EXPORT_ROOT / 'named' / 'gameobjects' / 'level_editor' / 'invisible_walkable.unit')
EDITOR_BLOCKER_TEMPLATE = (
    EXPORT_ROOT / 'named' / 'gameobjects' / 'level_editor' / 'unwalkable.unit')

FLOOR_MATERIAL = 'm_caverock_floor_01'
BOX_MATERIAL = 'm_planks'


def plane_mesh(size: float = 8.0):
    """A horizontal 8x8 quad at z=0, matching caverock_floor's template hull."""
    h = size / 2.0
    pos = np.array([[-h, -h, 0.0], [h, -h, 0.0], [-h, h, 0.0], [h, h, 0.0]],
                   dtype=np.float32)
    norm = np.tile(np.array([0.0, 0.0, 1.0], dtype=np.float32), (4, 1))
    uv = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0], [1.0, 1.0]], dtype=np.float32)
    idx = np.array([0, 1, 2, 1, 3, 2], dtype=np.int32)
    return pos, norm, uv, idx


def box_mesh(size: float = 1.0, native_unwalkable: bool = False):
    """A 1x1x1 box.

    `native_unwalkable` uses the editor unit's local box: x/y in [0,1], z in [-1,0].
    That is the frame its trailer's collision was serialized against.
    """
    h = size / 2.0
    faces = [
        ((-1, -1, -1), (-1, -1, 1), (-1, 1, -1), (-1, 1, 1), (-1, 0, 0)),
        ((1, -1, -1), (1, 1, -1), (1, -1, 1), (1, 1, 1), (1, 0, 0)),
        ((-1, -1, -1), (1, -1, -1), (-1, -1, 1), (1, -1, 1), (0, -1, 0)),
        ((-1, 1, -1), (-1, 1, 1), (1, 1, -1), (1, 1, 1), (0, 1, 0)),
        ((-1, -1, -1), (-1, 1, -1), (1, -1, -1), (1, 1, -1), (0, 0, -1)),
        ((-1, -1, 1), (1, -1, 1), (-1, 1, 1), (1, 1, 1), (0, 0, 1)),
    ]
    pos, norm, uv, idx = [], [], [], []
    for a, b, c, d, n in faces:
        base = len(pos)
        for p in (a, b, c, d):
            x = (p[0] * 0.5 + 0.5) if native_unwalkable else p[0] * h
            y = (p[1] * 0.5 + 0.5) if native_unwalkable else p[1] * h
            z = (p[2] * 0.5 - 0.5) if native_unwalkable else p[2] * h
            pos.append([x, y, z])
            norm.append(n)
            uv.append((0.0, 0.0) if p == a else (1.0, 0.0) if p == b
                      else (0.0, 1.0) if p == c else (1.0, 1.0))
        idx.extend([base, base + 1, base + 2, base + 1, base + 3, base + 2])
    return (np.array(pos, dtype=np.float32), np.array(norm, dtype=np.float32),
            np.array(uv, dtype=np.float32), np.array(idx, dtype=np.int32))


def build_unit(template: Path, material: str, positions, normals, uv, indices,
               out: Path) -> Path:
    body = encode_unit([{
        'positions': positions, 'normals': normals, 'uvs': uv,
        'indices': indices, 'name': material,
    }])
    unit, tpl_meshes, gen_meshes = splice_into_template(body, template.read_bytes())
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(unit)
    print('  %-58s %6d B  template_meshes=%d body_meshes=%d'
          % (out, len(unit), tpl_meshes, gen_meshes))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', type=Path, default=DEFAULT_OUT)
    ap.add_argument('--mode', choices=('normal', 'editor'), default='normal')
    ap.add_argument('--floor-template', type=Path)
    ap.add_argument('--box-template', type=Path)
    args = ap.parse_args()

    if args.mode == 'editor':
        floor_tpl = args.floor_template or EDITOR_WALKABLE_TEMPLATE
        box_tpl = args.box_template or EDITOR_BLOCKER_TEMPLATE
        # The editor blocker is x/y in [0,1], z in [-1,0]; its plane is centred.
        blocker_native = True
    else:
        floor_tpl = args.floor_template or FLOOR_TEMPLATE
        box_tpl = args.box_template or BOX_TEMPLATE
        blocker_native = False

    print('mode          :', args.mode)
    print('floor template:', floor_tpl)
    print('box template  :', box_tpl)
    p, n, u, i = plane_mesh()
    build_unit(floor_tpl, FLOOR_MATERIAL, p, n, u, i,
               args.out / 'units_custom_duckomp_room_nav_walkable_proxy.unit')
    p, n, u, i = box_mesh(native_unwalkable=blocker_native)
    build_unit(box_tpl, BOX_MATERIAL, p, n, u, i,
               args.out / 'units_custom_duckomp_room_nav_blocker_proxy.unit')
    print('\nThe BODY is normal: a resident material, not m_collision_area/lambert1.')
    print('The trailer supplies the collision.  This is the 9H.125 control.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
