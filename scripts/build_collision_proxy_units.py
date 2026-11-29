#!/usr/bin/env python3
"""Build the two invisible, rotation-capable collision proxy units.

WHY ZERO-AREA BODIES
--------------------
A unit's collider is its template's fitted box (9H.46/9H.48), not the body mesh.  The
body only has to carry the unit through the renderer.  A triangle whose three vertices
are collinear has ZERO AREA, so it rasterises nothing, while its bounding box can still
span the template's hull exactly.  The body is therefore invisible, but it gives the
unit the same mesh box the template was compiled against.

The line runs along the template hull's diagonal, so the body bbox == the template hull:
  * walkable: floor template 0xea19fa9b9a9dc86a, hull (0,0,0)->(8,8,0), 108 B / 3 shapes.
  * blocker : wall template  0x049c1255ed663e67, hull (0,-0.16,0)->(4.003,1,6), 136 B.
The level then scales/rotates the proxy unit; the collider follows that transform exactly.
No visible proxy body, no runtime spawn_box, no AABB fallback.

Usage:
  python3 scripts/build_collision_proxy_units.py [--out DIR]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gltf_to_unit import encode_unit                       # noqa: E402
from glb_to_template_unit import splice_into_template      # noqa: E402
from unit_physics import first_mesh_bbox                   # noqa: E402

ROOT = HERE.parent
UNIT_ORIG = ROOT / 'scripts' / '.unit orig'
DEFAULT_OUT = ROOT / 'scripts' / 'arena_mod' / 'units'

FLOOR_TEMPLATE = UNIT_ORIG / '0xea19fa9b9a9dc86a.unit'     # caverock_floor_4c_4c
WALL_TEMPLATE = UNIT_ORIG / '0x049c1255ed663e67.unit'      # crypt_wall_2c
FLOOR_MATERIAL = 'm_caverock_floor_01'
WALL_MATERIAL = 'm_planks'


def line_mesh(lo, hi):
    """Three collinear points spanning the bbox lo..hi - zero area, exact bbox."""
    a = np.array(lo, dtype=np.float32)
    b = (a + np.array(hi, dtype=np.float32)) * 0.5
    c = np.array(hi, dtype=np.float32)
    pos = np.vstack([a, b, c]).astype(np.float32)
    norm = np.tile(np.array([0.0, 0.0, 1.0], dtype=np.float32), (3, 1))
    uv = np.array([[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]], dtype=np.float32)
    idx = np.array([0, 1, 2], dtype=np.int32)
    return pos, norm, uv, idx


def build(template: Path, material: str, lo, hi, out: Path) -> Path:
    pos, norm, uv, idx = line_mesh(lo, hi)
    body = encode_unit([{
        'positions': pos, 'normals': norm, 'uvs': uv, 'indices': idx,
        'name': material,
    }])
    unit, tpl_meshes, gen_meshes = splice_into_template(body, template.read_bytes())
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(unit)
    tlo, thi, _tail = first_mesh_bbox(unit)
    assert all(abs(tlo[i] - lo[i]) <= 1e-3 and abs(thi[i] - hi[i]) <= 1e-3
               for i in range(3)), ('body bbox must equal the template hull',
                                    tlo, thi, lo, hi)
    print('  %-58s %6d B' % (out.name, len(unit)))
    print('      template %s mesh_before=(%.4g,%.4g,%.4g)->(%.4g,%.4g,%.4g)'
          % (template.name, *first_mesh_bbox(template.read_bytes())[0],
             *first_mesh_bbox(template.read_bytes())[1]))
    print('      built body bbox (%.4g,%.4g,%.4g)->(%.4g,%.4g,%.4g)  meshes %d/%d'
          % (*tlo, *thi, gen_meshes, tpl_meshes))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', type=Path, default=DEFAULT_OUT)
    # THE RESOURCE PATHS OF THE TWO UNITS.  The file name is derived from the path exactly as
    # mod_bundle_builder's `source` convention does (`units/<path with / -> _>.unit`), so a
    # level that needs its own proxy paths (and its own dev unit folder) can have them.
    ap.add_argument('--walkable-unit', default='units/custom/duckomp_room/collision_walkable_proxy',
                    help='resource path of the walkable proxy unit')
    ap.add_argument('--blocker-unit', default='units/custom/duckomp_room/collision_blocker_proxy',
                    help='resource path of the blocker proxy unit')
    args = ap.parse_args()

    def source_for(path: str) -> Path:
        # The file lives in the `units/` output dir and is named for the resource path with
        # its separators flattened - `units/custom/x/thing` -> `units_custom_x_thing.unit`.
        # That is exactly the `source` mod_bundle_builder derives for the same path.
        return args.out / (path.replace('/', '_') + '.unit')

    print('collision proxy units (zero-area line bodies, native fitted trailers)')
    build(FLOOR_TEMPLATE, FLOOR_MATERIAL, (0.0, 0.0, 0.0), (8.0, 8.0, 0.0),
          source_for(args.walkable_unit))
    build(WALL_TEMPLATE, WALL_MATERIAL, (0.0, -0.16, 0.0), (4.003, 1.0, 6.0),
          source_for(args.blocker_unit))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
