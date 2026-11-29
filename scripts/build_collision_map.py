#!/usr/bin/env python3
"""Write the collision manifest for a GLB: `_walkable` quads and `_cbb` boxes.

    python3 scripts/build_collision_map.py <level.glb> \
        --level modules/d01_hub_room/custom_duckomp_room \
        --grid scripts/arena_mod/build/grid.json \
        --out-json scripts/arena_mod/build/collision.json \
        --out-lua ../GauntletModLoader/mods/functions/CollisionAuthoring/data/custom_duckomp_room.lua

The manifest is the object's own geometry, not a template hull: one thin box per
`_walkable` quad, one oriented bbox per `_cbb` object.  `collision_map.py` owns the
algorithm; this file owns the CLI, frame detection and the strict-mode exit.

FRAMES.  The level builder has two independent questions (`level_from_glb.build`):
positions use the layout's world up, mesh rotations use the mesh data's up.  This CLI
uses the same functions and the same `--mesh-frame` / `--placements-frame` overrides, so
a build can never put the collision in a different frame from the visual units.  The
quilt passes `mesh_frame: "y-up"`; the explicit override is therefore the normal case,
and `auto` exists for a scene whose normals answer the question.

STRICT BY DEFAULT.  A `_walkable` triangle with no coplanar partner, or a quad that is
not a rectangle, cannot be covered exactly by one 4-vertex plane.  The build refuses
instead of shipping an invisible floor that over-covers the level.  Pass
`--allow-triangles` / `--allow-non-rect` to turn those into `approx` primitives, and the
manifest will say so per box.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from collision_map import (build_primitives, manifest, proxy_placements,  # noqa: E402
                           sanitize_level_name, selftest, template_hull,
                           write_json, write_lua, write_proxy_map)
from level_from_glb import (AXIS_NAME, baked_nodes, base_name, detect_mesh_up,  # noqa: E402
                            detect_vertical, detect_world_up, read_glb, x_deg_for)


def detect_frames(js: dict, mesh_frame: str, placements_frame: str):
    """(pos_deg, mesh_deg, notes) using level_from_glb's own rules.

    `pos_deg` rotates the layout's positions into engine space (the level uses
    `-x_deg_for(world_up)`); `mesh_deg` rotates the mesh vertices into engine space.  A
    self-consistent export has the SAME signed rotation for both (+90 for a normal Blender
    Y-up file); the level's own `deg_mesh` is `-pos_deg` because it is the engine->file
    direction, which is why comparing those two directly would flag every Y-up file.
    """
    by_base = {}
    for n in js.get('nodes', []):
        if 'mesh' in n:
            by_base.setdefault(base_name(str(n.get('name', ''))), []).append(str(n.get('name', '')))
    notes = []
    mesh_up, mesh_why = detect_mesh_up(js, by_base)
    axis, axis_why = detect_vertical(js, by_base)
    world_up, world_why = detect_world_up(js, by_base, mesh_up)
    if world_up is None:
        world_up = 2 * axis
        world_why = '%s; assuming +%s is up' % (axis_why, 'XYZ'[axis])
    pos_deg = -x_deg_for(world_up)
    if mesh_up is None:
        mesh_deg = pos_deg
        mesh_why = 'no mesh normal to judge by; using the layout frame (%+d)' % mesh_deg
    else:
        name = AXIS_NAME[mesh_up]
        mesh_deg = {'+Y': 90, '-Y': -90, '+Z': 0, '-Z': 180}.get(name, 90)
        if name not in ('+Y', '-Y', '+Z', '-Z'):
            mesh_why += '; no X rotation can map it to +Z, assuming +90'
    if mesh_frame != 'auto':
        mesh_deg = {'y-up': 90, 'engine': 0}[mesh_frame]
        mesh_why = 'FORCED by --mesh-frame %s' % mesh_frame
    if placements_frame != 'auto':
        world_up = {'y-up': 2, 'engine': 4}[placements_frame]
        pos_deg = -x_deg_for(world_up)
        world_why = 'FORCED by --placements-frame %s' % placements_frame
    notes.append('placements: %s -> positions %+d deg' % (world_why, pos_deg))
    notes.append('meshes    : %s -> vertices %+d deg' % (mesh_why, mesh_deg))
    if mesh_deg != pos_deg:
        notes.append('MIXED EXPORT: the layout is %+d and the meshes are %+d; both changes '
                     'are applied, exactly as level_from_glb does' % (pos_deg, mesh_deg))
    return pos_deg, mesh_deg, notes


def load_grid(path: Path, pos_deg: int):
    if not path or not path.exists():
        return None
    grid = json.loads(path.read_text())
    grid = dict(grid)
    grid['pos_deg'] = pos_deg
    return grid


def parse_cull(spec: str, origin: str, pos_deg: int):
    """`WxL,cell` - the SAME convention level_from_glb uses: 1x4,16 = 1 wide (north-south)
    by 4 long (east-west) cells of 16 units.  Keeping the two parsers on one convention is
    the only way the collision cull can agree with the level cull.
    """
    if not spec:
        return None
    cells_ns, rest = spec.lower().split('x', 1)
    cells_ew, cell_units = rest.split(',', 1)
    ox, oy = (0.0, 0.0)
    if origin:
        parts = origin.split(',')
        ox, oy = float(parts[0]), float(parts[1])
    return {'cells_ew': float(cells_ew), 'cells_ns': float(cells_ns),
            'cell_units': float(cell_units), 'origin': [ox, oy], 'pos_deg': pos_deg}


def resolve_out(path_text: str, level: str, suffix: str) -> Path:
    """A directory means `<sanitized level>.<suffix>`; a file is used verbatim."""
    p = Path(path_text)
    if p.suffix.lower() != '.' + suffix:
        return p / ('%s.%s' % (sanitize_level_name(level), suffix))
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('glb', nargs='?', type=Path,
                    help='the level GLB (the same export the level build reads)')
    ap.add_argument('--selftest', action='store_true',
                    help='run the synthetic quad/cube/triangle checks and exit')
    ap.add_argument('--level', default='',
                    help='the engine level path the manifest is for, e.g. '
                         'modules/d01_hub_room/custom_duckomp_room')
    ap.add_argument('--grid', type=Path, default=None,
                    help='build/grid.json from snap_level_to_grid; its snap and scale are '
                         'applied in the node local frame, exactly as the level applies them')
    ap.add_argument('--out-json', default=None,
                    help='a .json file, or a directory to write <level>.json into')
    ap.add_argument('--out-lua', default=None,
                    help='a .lua file, or a directory to write <level>.lua into (the '
                         'CollisionAuthoring mod reads this with Mods.file.dofile)')
    ap.add_argument('--proxy-map-out', default=None, metavar='FILE',
                    help='write the oriented proxy placement map for level_from_glb '
                         '--proxy-map.  MUST be generated WITHOUT --grid: the level snap '
                         'applies the piece transform to the proxy records with the level.')
    ap.add_argument('--walkable-proxy-unit', default=None,
                    help='engine unit path of the zero-area walkable proxy')
    ap.add_argument('--blocker-proxy-unit', default=None,
                    help='engine unit path of the zero-area blocker proxy')
    ap.add_argument('--walkable-proxy-template', type=Path, default=None,
                    help='the native floor .unit whose hull the walkable proxy wears')
    ap.add_argument('--blocker-proxy-template', type=Path, default=None,
                    help='the native wall .unit whose hull the blocker proxy wears')
    ap.add_argument('--mesh-frame', choices=('auto', 'y-up', 'engine'), default='auto',
                    help='the mesh data frame; y-up is the normal Blender export and what '
                         'the quilt config forces')
    ap.add_argument('--placements-frame', choices=('auto', 'y-up', 'engine'), default='auto',
                    help='the layout frame; y-up is the normal Blender export and what the '
                         'quilt config forces')
    ap.add_argument('--walkable-thickness', type=float, default=0.05,
                    help='the thin box thickness for a _walkable quad (default 0.05, the '
                         'native floor patch is 0.05 thick)')
    ap.add_argument('--walkable-min-up', type=float, default=0.01,
                    help='a _walkable face must have a world normal z at least this large '
                         '(default 0.01: horizontal-ish surfaces only; walls and undersides '
                         'are skipped, so a solid prop marked _walkable emits only its top). '
                         'Use a negative value to keep downward faces for a diagnostic.')
    ap.add_argument('--cbb-min-thickness', type=float, default=0.05,
                    help='minimum z extent for a flat _cbb object (default 0.05)')
    ap.add_argument('--allow-triangles', action='store_true',
                    help='approximate a lone triangle with its in-plane AABB, marked approx')
    ap.add_argument('--allow-non-rect', action='store_true',
                    help='approximate a non-rectangular quad with its in-plane AABB, marked approx')
    ap.add_argument('--slice', type=int, default=0, metavar='N',
                    help='cover a non-rectangular quad with N thin rectangles (N>=2), marked '
                         'approx; 0 refuses in strict mode.  A trapezoid is the normal case: '
                         'one box cannot be one, but N strips bound the error to 1/N.')
    ap.add_argument('--include-masters', action='store_true',
                    help='also emit primitives for palette LIB_ masters (normally only placed '
                         'instances are collision)')
    ap.add_argument('--quilt-cull', default=None, metavar='WxL,CELL',
                    help='the same WxL,cell cull box level_from_glb uses: 1x4,16 = 1 cell '
                         'north-south, 4 east-west, 16 units a cell')
    ap.add_argument('--quilt-origin', default=None, metavar='X,Y',
                    help='the cull box origin (LEVEL_ROOT), as build_level_mod passes it')
    ap.add_argument('--spawn-template', default='static',
                    help='the physics-properties name the runtime spawner passes (arg 4); '
                         '"static" is the shipped floor/wall template')
    ap.add_argument('--spawn-walkable-filter', default='floor',
                    help='the collision filter for walkable boxes (arg 5), normally floor')
    ap.add_argument('--spawn-blocker-filter', default='wall',
                    help='the collision filter for blocker boxes (arg 5), normally wall')
    ap.add_argument('--spawn-material', default='stone',
                    help='the material name the runtime spawner passes (arg 6), normally stone')
    ap.add_argument('--spawn-order', choices=('pos,half', 'half,pos'), default='pos,half',
                    help='which vector is arg 2; pos,half is the working hypothesis and the '
                         'CollisionProbe settles it in game')
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.glb:
        ap.error('a GLB is required unless --selftest is used')
    if not args.out_json and not args.out_lua:
        ap.error('pass --out-json and/or --out-lua')

    js = read_glb(args.glb)
    if baked_nodes(js):
        print('REFUSING: %s has NO node transforms - every object was applied into its mesh.'
              % args.glb)
        print('          The collision map needs each object\'s own TRS; re-export with the')
        print('          transforms left on the objects (build_level_mod.py refuses this too,')
        print('          unless --reference recovers them; this CLI does not implement that).')
        return 1
    pos_deg, mesh_deg, notes = detect_frames(js, args.mesh_frame, args.placements_frame)
    print('collision: %s' % args.glb)
    for line in notes:
        print('  frame  : %s' % line)
    grid = load_grid(args.grid, pos_deg) if args.grid else None
    if grid:
        print('  grid   : snap %s, scale %s' % (grid.get('snap'), grid.get('scale')))
    cull = parse_cull(args.quilt_cull, args.quilt_origin, pos_deg)
    if cull:
        print('  cull   : %.3g x %.3g cells of %.3g at (%+.3f, %+.3f)'
              % (cull['cells_ew'], cull['cells_ns'], cull['cell_units'],
                 cull['origin'][0], cull['origin'][1]))



    prims, problems, stats = build_primitives(
        js, pos_deg, mesh_deg, grid,
        walkable_thickness=args.walkable_thickness,
        cbb_min_thickness=args.cbb_min_thickness,
        strict=not (args.allow_triangles or args.allow_non_rect),
        allow_triangles=args.allow_triangles,
        allow_non_rect=args.allow_non_rect,
        include_masters=args.include_masters,
        cull=cull,
        slice_n=args.slice,
        walkable_min_up=args.walkable_min_up)
    for kind in ('walkable', 'blocker'):
        fams = stats['families'][kind]
        shown = (': ' + ', '.join(fams[:8]) + (' ...' if len(fams) > 8 else '')) if fams else ' (none)'
        print('  marker : %-9s %d family/families%s' % (kind, len(fams), shown))
    print('  result : %d walkable plane(s) from %d node(s), %d blocker box(es) from %d node(s),'
          ' %d source-approx, %d AABB-approx'
          % (stats['walkable'], stats['walkable_nodes'], stats['blocker'],
             stats['blocker_nodes'], stats['approx'], stats['aabb_approx']))
    # STACKED MARKERS: all of a kind landing on ONE spot means the author's NAV objects lost
    # their transforms (a scene edit zeroed their Location, so every mesh is at its own local
    # coordinates near the origin).  Measured on quilt_test_encounter 2026-11-05: 9 blocker
    # boxes and 3 walkable planes all at ~ (0,0), i.e. one corner of the room, while the ramp
    # and pit edges they were meant to protect had nothing.  Say so instead of shipping it
    # silently - it is not this tool's place to invent the missing positions.
    for kind in ('blocker', 'walkable'):
        cents = [tuple(round(v, 2) for v in p.center) for p in prims if p.kind == kind]
        if len(cents) > 1 and len(set(cents)) < len(cents):
            top = sorted({c: cents.count(c) for c in set(cents)}.items(),
                         key=lambda kv: -kv[1])[0]
            print('  *** %d of %d %s marker(s) share ONE placement %s - the NAV objects look '
                  'like they lost their transforms' % (top[1], len(cents), kind, top[0]))
    if problems:
        print('  PROBLEMS (%d):' % len(problems))
        for p in problems:
            print('    - %s' % p)
        if not (args.allow_triangles or args.allow_non_rect):
            print('  REFUSING: a _walkable mesh did not decompose into exact 4-vertex planes.')
            print('           Fix the mesh, or pass --allow-triangles / --allow-non-rect to')
            print('           ship an approximate AABB that the manifest marks approx=true.')
            return 1
    if args.proxy_map_out:
        if grid:
            print('  proxy  : REFUSING --proxy-map-out with --grid - the level snap applies')
            print('           the piece transform to the proxy records; a post-grid map would')
            print('           be transformed twice.  Run this map generator without --grid.')
            return 1
        missing = [name for name, val in (
            ('--walkable-proxy-unit', args.walkable_proxy_unit),
            ('--blocker-proxy-unit', args.blocker_proxy_unit),
            ('--walkable-proxy-template', args.walkable_proxy_template),
            ('--blocker-proxy-template', args.blocker_proxy_template)) if not val]
        if missing:
            print('  proxy  : --proxy-map-out needs %s' % ', '.join(missing))
            return 1
        walk_hull = template_hull(args.walkable_proxy_template)
        block_hull = template_hull(args.blocker_proxy_template)
        instances = proxy_placements(prims, args.walkable_proxy_unit,
                                     args.blocker_proxy_unit, walk_hull, block_hull)
        proxy_out = Path(args.proxy_map_out)
        write_proxy_map(instances, proxy_out, args.level)
        print('  proxy  : %d oriented record(s) -> %s' % (len(instances), proxy_out))
        print('           walkable hull centre/ext %s / %s' % (walk_hull[0], walk_hull[1]))
        print('           blocker  hull centre/ext %s / %s' % (block_hull[0], block_hull[1]))
        if instances:
            sample = instances[0]
            print('           first: %s t=%s s=%s' % (sample['unit'], sample['position'],
                                                      sample['scale']))
    spawn = {
        'template': args.spawn_template,
        'walkable_filter': args.spawn_walkable_filter,
        'blocker_filter': args.spawn_blocker_filter,
        'material': args.spawn_material,
        'order': args.spawn_order,
        'require_static': True,
    }
    doc = manifest(prims, args.level, stats, spawn)
    if args.out_json:
        out = resolve_out(args.out_json, args.level, 'json')
        write_json(doc, out)
        print('  json   : %s' % out)
    if args.out_lua:
        out = resolve_out(args.out_lua, args.level, 'lua')
        write_lua(doc, out)
        print('  lua    : %s' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main())

