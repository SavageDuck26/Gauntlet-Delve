#!/usr/bin/env python3
"""Build the whole custom level mod from the author's Blender scene, in one command.

    python3 scripts/build_level_mod.py scripts/arena_mod/custom_run_mod.json --export

STEPS
  1. EXPORT (with --export): blender --background <build.blend> --python blender_export_glb.py
     -- <build.glb>.  The export settings and the reason for each live in blender_export_glb.py.
  2. UNITS: one build_own_units.py run per own unit, each with the template that decides its
     physics and material binding (FINDINGS 9H.31 - the template's mesh count has to match the
     body's, and the builder keeps that true).
  3. LEVEL: level_from_glb.py --scratch, binding each own unit's node base name to its unit
     resource path, so every placement resolves to OUR hash.
  4. BUNDLE: mod_bundle_builder.py --flat into the game's mods/bundles/<name>.
  5. VERIFY: check_deployed_bundle.py on the deployed bytes - resource count vs manifest AND
     bundle.ini, payloads tight, every unit's mesh_count against the native template it wears,
     every placement hash present as a unit in this package.

STALENESS GUARD.  If the .blend is newer than the .glb and --export was not given, this REFUSES.
`--force` no longer bypasses that guard (author rule, 2026-11-03: ALWAYS build from the blend).  Use
`--export` so the GLB is the scene the author is looking at; an explicit `--glb` is acceptable only
when it is a fresh export.  That is not paranoia: it is how a build ends up showing a scene older
than the one the author is looking at (2026-10-18: blend 11:30, glb 09:50).

CONFIG - a "build" block in the mod json (paths may be absolute or relative to the mod dir):
  "build": {
    "blend":  "Lost_Mine_Of_Tom'Aud.blend",
    "glb":    "Levels/Lost_Mine_Of_Tom'Aud.glb",
    "skeleton": "assets/exports-samples/samples/level_24abcdf4b1fb4d4a.level",
    "own_units": [
      {"base": "Floor", "unit": "units/custom/duckomp_room/floor",
       "template": ".unit orig/0x6369abda98cf91a5.unit"},
      {"base": "Stair", "unit": "units/custom/duckomp_room/stair",
       "template": ".unit orig/0xc512fd67e8213eec.unit"},
      {"base": "Medieval Crane", "unit": "units/custom/duckomp_room/crane",
       "template": ".unit orig/0x432ffd51ba8d0fc3.unit"}
    ],
    "deploy_dir": "<game>/mods/bundles",
    "mesh_frame": "auto"
  }
"""
from __future__ import annotations

import argparse
import pathlib
import re
import datetime
import json
import struct
import subprocess
import sys
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_GAME = Path.home() / '.local/share/Steam/steamapps/common/Gauntlet'

sys.path.insert(0, str(HERE))
import level_from_glb                                              # noqa: E402
from level_from_glb import (base_name, dev_key_base, dev_kind_map,   # noqa: E402
                            dev_name_overlaps, dev_unit_tags, dev_unit_slug,
                            lib_master_bases, read_glb, to_engine_position)
from bundle_tools import murmur_hash64                              # noqa: E402


def run(cmd: list, label: str) -> bool:
    print('\n=== %s' % label)
    print('    %s' % ' '.join(str(c) for c in cmd))
    proc = subprocess.run([str(c) for c in cmd], cwd=ROOT, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print((proc.stdout or '').rstrip())
    if proc.returncode != 0:
        print('\n!!! %s FAILED (exit %d) - stopping here' % (label, proc.returncode))
        return False
    return True


def resolve(base: Path, value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (base / p)


def stamp(p: Path) -> str:
    return datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')


def level_origin(glb, origin_node, deg_pos):
    """The level origin as the SCENE states it: the marker root's engine position.

    The scene carries an empty - `LEVEL_ROOT` - that marks the level origin.  That is the point the
    piece is authored about, the point the cull box belongs on, and the pivot the whole piece has to
    scale about; the content's own bounding box is NOT it, and snapping the bounding box's corner onto
    the origin (which is what this did) throws the level an arbitrary distance sideways - 85 units on
    quilt_test, which is most of a cell.
    """
    if not origin_node:
        return None
    js = read_glb(glb)
    for n in js.get('nodes', []):
        if str(n.get('name', '')) == origin_node:
            t = n.get('translation') or [0.0, 0.0, 0.0]
            return to_engine_position(list(t), deg_pos)
    print('grid    : WARNING - no node called %r in the export; the piece will be anchored on its '
          'own content again' % origin_node)
    return None


def snap_level_to_grid(level_path, quilt, origin=None, grid_out=None, z_shift=True,
                       logic_units=()):
    """Fit a level's placements to the CELLS its name declares, and put it on the grid (FINDINGS 9H.59).

    Two steps, both on the DEPLOYED level bytes:

      1. SNAP: translate every placement so the content's minimum corner is the piece origin (0, 0), which
         is the cell corner the dungeon places a piece by;
      2. AUTO-SCALE (`auto_scale`): scale positions and each placement's own scale so the footprint fills
         the declared cells.  One cell is 16 x 16 units, the piece's LENGTH runs along x (its east-west
         "through" sides) and its WIDTH along y.  `fill` scales each axis independently to exactly fill
         the box (which distorts the props if the scene's own aspect is wrong - the factors are printed),
         `fit` uses one uniform factor so it fits without distorting, and `fill_x` scales only the
         through axis (the hall reaches its end cells) while leaving the cross-section at 1.0 -
         unless it would overflow the cell, in which case it shrinks y just enough to fit.

    The SCALE lives in the record's transform lead, which the engine reads SHIFTED: unit i's scale is the
    three floats at record i+1's +4, and the last unit's are in the reserved block 24 bytes past the table
    (9H.36).  Positions are at record +0x30.
    """
    import struct
    try:
        blob = bytearray(level_path.read_bytes())
    except OSError as exc:
        print('grid    : could not read %s (%s)' % (level_path, exc))
        return
    count = struct.unpack_from('<I', blob, 4)[0]
    if not count:
        return
    table_end = 128 + count * 72
    # UNITS THAT MUST NOT DRIVE THE AUTO-SCALE (2026-11-04).  A decorative low wall placed just
    # outside the floor would otherwise become the content's x-extreme and shrink the hall: the
    # `caverock_wall_low_2c` row sits at 57.37 while the floor ends at 56, so `fill_x` went from
    # 1.1429 to 1.1156 and the full walls/floor stopped ~1.5 units short of the cell edge (the
    # "east side doesn't close" report).  `quilt.scale_ignore` names FULL unit paths; their
    # records are excluded from the scale bounds and the content report, but are still scaled and
    # placed with the level (the wall keeps its position relative to the floor).
    ignore_hashes = {murmur_hash64(str(n), 0) for n in (quilt.get('scale_ignore') or [])}
    # LOGIC RECORDS ARE NOT CONTENT (2026-11-05).  The collision proxies and the spawn/skydome
    # markers are LEVEL RECORDS like any placement, and this extent used to include them: a
    # walkable proxy sitting 2.67 west / 4.35 south of the piece (the plank ramp's NAV plane)
    # made the "content" 50.67 x 52.35, and `fill` then squashed the whole room by
    # x 0.9473 / y 0.5098 (measured in game as "smushed north-south").  A proxy or a marker
    # must never decide the piece's size - it follows the geometry, not the other way round.
    ignore_hashes |= {murmur_hash64(str(n), 0) for n in logic_units if n}

    def scale_slot(i):
        """Where unit i's three scale floats live.

        The transform lead is 76 bytes (flag + scale + padding) in a 72-byte record, so the engine
        reads it SHIFTED: unit i's lead is at record +0x48, i.e. the next record's +0..24
        (`shift_leads_forward`).  One formula covers every record, because for the last one the
        lead lands in the 24-byte tail reserved after the table: 128 + 72*i + 76 == table_end + 4.

        NOT table_end + 28: that is 4 bytes into the per-unit POINTER TABLE at table_end + 24, and
        overwriting its first entry makes the loader memcpy from a garbage address - the
        0xC0000005 in FUN_005fea30 (FINDINGS 9H.23.2) that crashed the level load (9H.65).
        """
        return 128 + i * 72 + 76

    lo = [1e18] * 3
    hi = [-1e18] * 3
    for i in range(count):
        if struct.unpack_from('<Q', blob, 128 + i * 72 + 0x20)[0] in ignore_hashes:
            continue
        for k, off in enumerate((0x30, 0x34, 0x38)):
            v, = struct.unpack_from('<f', blob, 128 + i * 72 + off)
            lo[k] = min(lo[k], v)
            hi[k] = max(hi[k], v)

    # 1. SNAP TO THE LEVEL ORIGIN.  When the scene has a marker root, the content is already authored
    # relative to it and the ONLY correct translation is the one that puts that marker on the record
    # origin - usually none at all.  Only a scene with no marker falls back to its own bounding box.
    if origin is not None:
        dx, dy = -origin[0], -origin[1]
        # THE FLOOR ANCHOR OWNS Z.  When quilt.floor_at is set, level_from_glb has already
        # shifted every placement so the piece's MAIN floor sits on LEVEL_ROOT's height; adding
        # -origin.z here as well would move the room off the floor it was just anchored to.
        dz = -origin[2] if z_shift else 0.0
    else:
        dx, dy = -lo[0], -lo[1]
        dz = 0.0
    for i in range(count):
        base = 128 + i * 72 + 0x30
        px, py, pz = struct.unpack_from('<fff', blob, base)
        struct.pack_into('<fff', blob, base, px + dx, py + dy, pz + dz)
    if origin is not None and z_shift:
        print('grid    : anchored on the scene\'s own level origin (marker root) - content shifted '
              'by (%+.2f, %+.2f, %+.2f) so the marker sits at the record origin, height included'
              % (dx, dy, dz))
    elif origin is not None:
        print('grid    : anchored on the scene\'s own level origin in x/y (%+.2f, %+.2f); z is '
              'set by the FLOOR anchor, not by LEVEL_ROOT\'s own height' % (dx, dy))
    elif dx or dy:
        print('grid    : snapped by (%+.2f, %+.2f) so the content starts on the piece origin' % (dx, dy))
    lo = [lo[0] + dx, lo[1] + dy, lo[2]]
    hi = [hi[0] + dx, hi[1] + dy, hi[2]]

    # 2. AUTO-SCALE to the declared cells
    cell = float(quilt.get('cell_units', 16))
    wide = float(quilt.get('cells_ns', 1))
    long_ = float(quilt.get('cells_ew', 1))
    mode = str(quilt.get('auto_scale', 'fill'))
    if mode.startswith('cull_'):        # culled already, in level_from_glb (9H.62); now fit the cells
        mode = mode[len('cull_'):]
    ext = [hi[k] - lo[k] for k in range(3)]
    target_x, target_y = long_ * cell, wide * cell
    # REACH FROM THE LEVEL ORIGIN, which is the pivot: how far the content goes from it, both ways.
    reach_x = max(abs(lo[0]), abs(hi[0]), 1e-6)
    reach_y = max(abs(lo[1]), abs(hi[1]), 1e-6)
    if mode == 'root':
        # ONE uniform factor about the level origin - the piece grows evenly and nothing shears.
        # Measured FROM THE MARKER, not from the extent: the author authors the piece out from
        # LEVEL_ROOT, so the distance that has to reach the cell edge is the distance from the root.
        # Switching this to the extent rescaled AND shifted the whole piece - do not.
        f = min(target_x / reach_x, target_y / reach_y)
        fx = fy = f
    elif mode == 'root_fill':
        # per axis about the origin: fills the cells exactly, and shears by the ratio of the factors
        fx = target_x / reach_x if reach_x > 1e-6 else 1.0
        fy = target_y / reach_y if reach_y > 1e-6 else 1.0
    elif mode == 'fill_x':
        # THE THROUGH AXIS ONLY.  A quilt hall must reach its end cells, but its north-south
        # cross-section is the author's geometry.  Do NOT stretch it to fill the cell; only SHRINK
        # it if it would overflow the cell (the 2026-11-03 wall edit measured 17.08 across a
        # 16-unit cell).  Never scale y up: a narrow cross-section keeps its authored size.
        fx = target_x / reach_x if reach_x > 1e-6 else 1.0
        fy = min(1.0, target_y / ext[1]) if ext[1] > 1e-6 else 1.0
    elif mode == 'fit':
        f = min(target_x / ext[0], target_y / ext[1]) if ext[0] > 1e-6 and ext[1] > 1e-6 else 1.0
        fx = fy = f
    elif mode in ('fill', 'auto'):
        fx = target_x / ext[0] if ext[0] > 1e-6 else 1.0
        fy = target_y / ext[1] if ext[1] > 1e-6 else 1.0
    else:
        fx = fy = 1.0
    if mode != 'none' and (abs(fx - 1.0) > 1e-6 or abs(fy - 1.0) > 1e-6):
        for i in range(count):
            base = 128 + i * 72 + 0x30
            px, py, pz = struct.unpack_from('<fff', blob, base)
            struct.pack_into('<fff', blob, base, px * fx, py * fy, pz)
            slot = scale_slot(i)
            sx, sy, sz = struct.unpack_from('<fff', blob, slot)
            if abs(sx) < 1e-9:
                sx = sy = sz = 1.0
            struct.pack_into('<fff', blob, slot, sx * fx, sy * fy, sz)
        print('grid    : auto-scaled %s by x %.4f, y %.4f (per-placement scale included)'
              % (mode, fx, fy))
    # GUARD (FINDINGS 9H.65, extended 2026-11-04).  The per-unit POINTER TABLE starts 24 bytes past
    # the record table and is read one entry per unit; an entry is used as a pointer and memcpy'd
    # from.  Writing the last record's transform lead anywhere else silently overwrites the first
    # entry and the level dies in memcpy (0xC0000005 in FUN_005fea30) with nothing in the log.
    #
    # IT IS NO LONGER ALL ZEROS.  A camera marker needs a property list, so its entry is the
    # ABSOLUTE file offset of that list (FINDINGS 9H.143).  The snap only rewrites positions and
    # scales - the file size and the section layout do not move - so the offsets stay valid.  The
    # old "must be zero" test would refuse every camera build; instead, prove every nonzero entry
    # points into the data area (after this table, before the metadata section h[14]) and that its
    # property list parses and ends inside that area.  Anything else still refuses.
    ptr = struct.unpack_from('<I', blob, 12)[0]
    meta_at = struct.unpack_from('<I', blob, 56)[0]      # h[14], the metadata start
    data_lo = ptr + 4 * count
    bad_ptr = []
    data_units = 0
    for i in range(count):
        off = struct.unpack_from('<I', blob, ptr + 4 * i)[0]
        if not off:
            continue
        data_units += 1
        if not (data_lo <= off < meta_at and off + 4 <= len(blob)):
            bad_ptr.append((i, off, 'outside the data area'))
            continue
        try:
            nprops = struct.unpack_from('<I', blob, off)[0]
            if nprops > 256:
                raise ValueError('property count %d' % nprops)
            q = off + 4
            for _ in range(nprops):
                ac, _key, typ = struct.unpack_from('<III', blob, q)
                q += 12
                if ac > 4096:
                    raise ValueError('array count %d' % ac)
                if typ in (1, 2):
                    q += 4 * ac
                elif typ == 3:
                    for _j in range(ac):
                        ln = struct.unpack_from('<I', blob, q)[0]
                        q += 4 + ((ln + 3) & ~3)
                else:
                    raise ValueError('type %d' % typ)
                if q > meta_at:
                    raise ValueError('list overruns the metadata section')
        except Exception as exc:
            bad_ptr.append((i, off, str(exc)))
    if bad_ptr:
        raise SystemExit('grid    : REFUSING - %d unit-data pointer(s) do not resolve: %r.  The '
                         'level would crash on load (9H.23.2/9H.65).' % (len(bad_ptr), bad_ptr[:3]))
    if data_units:
        print('grid    : kept %d unit-data pointer(s) (camera/marker property lists after the '
              'table); every list parses inside the data area' % data_units)
    level_path.write_bytes(bytes(blob))

    # RECORD THE TRANSFORM, so a location diff is exact instead of fitted (diff_locations.py).
    try:
        import json as _json
        # NEXT TO THE LEVEL, not to this script: every mod config has its own build dir, and a
        # hardcoded `arena_mod` path made a non-quilt build read another level's grid.
        _grid = (pathlib.Path(grid_out) if grid_out
                 else pathlib.Path(level_path).resolve().parent / 'build' / 'grid.json')
        _grid.parent.mkdir(parents=True, exist_ok=True)
        _grid.write_text(_json.dumps({'snap': [dx, dy, dz], 'scale': [fx, fy], 'cells': mode},
                                     indent=2) + '\n')
    except Exception as exc:                 # never fail a build over a diagnostic
        print('grid    : (could not record build/grid.json: %s)' % exc)

    # 3. SAY WHAT IT IS NOW, against what the name declares
    blob = bytearray(level_path.read_bytes())
    lo = [1e18] * 3
    hi = [-1e18] * 3
    for i in range(count):
        # THE DECORATIVE OUTER WALLS DO NOT COUNT AS THE PIECE'S EXTENT (quilt.scale_ignore).
        if struct.unpack_from('<Q', blob, 128 + i * 72 + 0x20)[0] in ignore_hashes:
            continue
        # A unit with per-instance data is LOGIC, not visual content: the camera marker's volume
        # deliberately reaches a margin past the walkable so the party at the edge is still inside
        # it.  Counting it made the piece look like it overlapped its neighbours.
        if struct.unpack_from('<I', blob, ptr + 4 * i)[0]:
            continue
        for k, off in enumerate((0x30, 0x34, 0x38)):
            v, = struct.unpack_from('<f', blob, 128 + i * 72 + off)
            lo[k] = min(lo[k], v)
            hi[k] = max(hi[k], v)
    w, l = (hi[1] - lo[1]) / cell, (hi[0] - lo[0]) / cell
    print('grid    : content %6.2f x %6.2f x %5.2f units = %.2f wide x %.2f long cells; the name '
          'declares %.0f x %.0f' % (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2], w, l, wide, long_))
    # THE THROUGH CELLS HAVE TO BE REACHED (FINDINGS 9H.63).  A straight quilt piece is placed by
    # its cells and then CONNECTED: the dungeon walks into it at one end cell and out of the other,
    # so a hall whose floor stops short of its far end has an opening with nothing behind it and
    # the generator will not use it.  Say where the floor actually starts and ends, per through
    # axis, instead of leaving it to be discovered in game.
    west, east = lo[0], hi[0]
    if mode == 'cull' or mode == 'cull_only':
        pass
    ends = []
    for name, got, want in (('west', west, 0.0), ('east', east, long_ * cell)):
        ends.append('%s %.2f/%.0f' % (name, got, want))
    print('grid    : through ends (east-west): %s' % ', '.join(ends))
    if east < long_ * cell - cell * 0.4 or west > cell * 0.4:
        print('grid    : *** the hall does not REACH both through cells: it runs %.2f..%.2f of a '
              '0..%.0f box.  A straight piece is entered at one end cell and left at the other, so '
              'the generator will not use one that stops short - extend the floor (or move it) until '
              'it spans the piece.' % (west, east, long_ * cell))

    if w > wide + 0.01 or l > long_ + 0.01:
        print('grid    : *** the content still EXCEEDS its declared cells - it will overlap its '
              'neighbours.  Set auto_scale, or scale the scene to %.0f x %.0f units.'
              % (wide * cell, long_ * cell))




def collision_lua_target(build: dict, mod_dir: Path, level_path: str):
    """The Lua data file a `build.collision` block writes, or None when it is off.

    A directory in `lua_out` means `<sanitized level>.lua`, the same name the collision
    builder uses.  Computing it here lets the build delete a STALE file up front: if a later
    step fails, the mod must not load collision from the previous level.
    """
    def sanitize_level_name(name: str) -> str:
        # Kept in step with collision_map.sanitize_level_name; this local copy avoids
        # importing the geometry module (and numpy) into the parent build process.
        return re.sub(r'[^A-Za-z0-9_.-]+', '_', (name or '').strip().strip('/')) or 'level'
    cfg = build.get('collision') or {}
    mode = str(cfg.get('mode', 'none')).lower()
    if mode in ('none', 'off', 'disabled', ''):
        return None
    out = cfg.get('lua_out')
    if not out:
        return None
    target = resolve(mod_dir, str(out))
    if target.suffix.lower() != '.lua':
        target = target / ('%s.lua' % sanitize_level_name(level_path))
    return target


def build_collision_proxies(glb: Path, level_path: str, mod_dir: Path, build: dict,
                            frame: str, quilt: dict, origin, unit_dir: Path):
    """Build the two zero-area proxy units and the PRE-grid oriented placement map.

    This is the rotation-capable route: each marker primitive becomes one level record with
    its own position, rotation and per-axis scale, so a yawed rail or stair step is exact.
    It must run BEFORE the level is written (the map is fed to level_from_glb --proxy-map)
    and WITHOUT --grid (snap_level_to_grid applies the piece transform with the level).
    """
    cfg = build.get('collision') or {}
    mode = str(cfg.get('mode', 'none')).lower()
    if mode not in ('proxy', 'units'):
        return True, None
    pcfg = cfg.get('proxy') or {}
    missing = [k for k in ('walkable_unit', 'blocker_unit', 'walkable_template',
                           'blocker_template') if not pcfg.get(k)]
    if missing:
        print('collision: mode proxy needs build.collision.proxy.%s' % ', '.join(missing))
        return False, None
    # THE UNITS' RESOURCE PATHS DECIDE THEIR FILE NAMES.  The builder used to hard-code
    # `units_custom_duckomp_room_collision_*`, so a second level that wanted its own proxy
    # paths (and therefore its own DEV UNIT DIRECTORY - the first unit resource's folder
    # decides where every generated unit goes) could not have them: both bundles would ship
    # `units/custom/duckomp_room/...` and a resource lookup could land in the other package.
    # The paths here are the ones the proxy map and the resources list below already use.
    if not run([sys.executable, HERE / 'build_collision_proxy_units.py',
                '--out', unit_dir,
                '--walkable-unit', str(pcfg['walkable_unit']),
                '--blocker-unit', str(pcfg['blocker_unit'])], 'collision proxy units'):
        return False, None
    map_out = resolve(mod_dir, str(pcfg.get('map_out') or 'build/proxy_placements.json'))
    json_out = resolve(mod_dir, str(cfg.get('json_out') or 'build/collision.json'))
    cmd = [sys.executable, HERE / 'build_collision_map.py', glb,
           '--level', level_path,
           '--mesh-frame', str(cfg.get('mesh_frame') or frame),
           '--placements-frame', str(cfg.get('placements_frame') or frame),
           '--walkable-thickness', '%g' % float(cfg.get('walkable_thickness', 0.05)),
           '--cbb-min-thickness', '%g' % float(cfg.get('cbb_min_thickness', 0.05)),
           '--out-json', str(json_out),
           '--proxy-map-out', str(map_out),
           '--walkable-proxy-unit', str(pcfg['walkable_unit']),
           '--blocker-proxy-unit', str(pcfg['blocker_unit']),
           '--walkable-proxy-template', str(resolve(HERE, str(pcfg['walkable_template']))),
           '--blocker-proxy-template', str(resolve(HERE, str(pcfg['blocker_template'])))]
    if int(cfg.get('slice', 0) or 0) >= 2:
        cmd += ['--slice', str(int(cfg['slice']))]
    if cfg.get('walkable_min_up') is not None:
        cmd += ['--walkable-min-up', '%g' % float(cfg['walkable_min_up'])]
    if cfg.get('allow_triangles'):
        cmd += ['--allow-triangles']
    if cfg.get('allow_non_rect'):
        cmd += ['--allow-non-rect']
    if cfg.get('include_masters'):
        cmd += ['--include-masters']
    if quilt and str(quilt.get('auto_scale', 'none')).startswith('cull'):
        cmd += ['--quilt-cull', '%gx%g,%g' % (float(quilt.get('cells_ns', 1)),
                                              float(quilt.get('cells_ew', 1)),
                                              float(quilt.get('cell_units', 16)))]
        if origin is not None:
            cmd += ['--quilt-origin=%.4f,%.4f' % (origin[0], origin[1])]
    if not run(cmd, 'collision proxy map  %s' % level_path):
        return False, None
    print('collision: oriented proxy map -> %s' % map_out)
    return True, map_out


def build_collision_data(glb: Path, level_path: str, mod_dir: Path, build: dict,
                         frame: str, quilt: dict, origin) -> bool:
    """Run build_collision_map.py for a `build.collision` block (AFTER snap_level_to_grid).

    The map is authored in the same frame the level uses: the same `--mesh-frame` /
    `--placements-frame`, the same quilt cull, and the `grid.json` the level was just
    snapped by.  The output Lua table is a mod file, not a bundle resource: the
    CollisionAuthoring mod reads it from `mods/functions/CollisionAuthoring/data/`.
    """
    cfg = build.get('collision') or {}
    mode = str(cfg.get('mode', 'none')).lower()
    if mode in ('none', 'off', 'disabled', ''):
        return True
    if mode in ('proxy', 'units'):
        # The oriented proxy records were written into the level BEFORE the snap; there is no
        # runtime Lua data to generate (and the stale one was already deleted up front).
        return True
    if mode != 'runtime':
        print('collision: unknown build.collision.mode %r (want "runtime" or "none")' % mode)
        return False
    target = collision_lua_target(build, mod_dir, level_path)
    if target is None:
        print('collision: mode runtime needs build.collision.lua_out')
        return False
    json_out = resolve(mod_dir, str(cfg.get('json_out') or 'build/collision.json'))
    grid = mod_dir / 'build' / 'grid.json'
    cmd = [sys.executable, HERE / 'build_collision_map.py', glb,
           '--level', level_path,
           '--mesh-frame', str(cfg.get('mesh_frame') or frame),
           '--placements-frame', str(cfg.get('placements_frame') or frame),
           '--walkable-thickness', '%g' % float(cfg.get('walkable_thickness', 0.05)),
           '--cbb-min-thickness', '%g' % float(cfg.get('cbb_min_thickness', 0.05)),
           '--out-json', str(json_out),
           '--out-lua', str(target)]
    if grid.exists():
        cmd += ['--grid', str(grid)]
    if int(cfg.get('slice', 0) or 0) >= 2:
        cmd += ['--slice', str(int(cfg['slice']))]
    if cfg.get('walkable_min_up') is not None:
        cmd += ['--walkable-min-up', '%g' % float(cfg['walkable_min_up'])]
    if cfg.get('allow_triangles'):
        cmd += ['--allow-triangles']
    if cfg.get('allow_non_rect'):
        cmd += ['--allow-non-rect']
    if cfg.get('include_masters'):
        cmd += ['--include-masters']
    if quilt and str(quilt.get('auto_scale', 'none')).startswith('cull'):
        cmd += ['--quilt-cull', '%gx%g,%g' % (float(quilt.get('cells_ns', 1)),
                                              float(quilt.get('cells_ew', 1)),
                                              float(quilt.get('cell_units', 16)))]
        if origin is not None:
            cmd += ['--quilt-origin=%.4f,%.4f' % (origin[0], origin[1])]
    spawn = cfg.get('spawn') or {}
    cmd += ['--spawn-template', str(spawn.get('template', 'static')),
            '--spawn-walkable-filter', str(spawn.get('walkable_filter', 'floor')),
            '--spawn-blocker-filter', str(spawn.get('blocker_filter', 'wall')),
            '--spawn-material', str(spawn.get('material', 'stone')),
            '--spawn-order', str(spawn.get('order', 'pos,half'))]
    ok = run(cmd, 'collision map  %s' % level_path)
    if ok:
        print('collision: mod data -> %s' % target)
        print('           sync it with install.sh --with-mods, or copy it into the game\'s')
        print('           mods/functions/CollisionAuthoring/data/ before launch')
    return ok

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('mod_json', type=Path)
    ap.add_argument('--export', action='store_true',
                    help='run Blender headless first, exporting build.glb from build.blend')
    ap.add_argument('--glb', type=Path, default=None,
                    help='override the GLB this build reads (a fresh export, say)')
    ap.add_argument('--blender', default=None,
                    help='Blender binary for --export.  Default: the build.blender in the mod '
                         'json, so the .blend is opened by the version that wrote it')
    ap.add_argument('--no-deploy', action='store_true',
                    help='build and verify, but do not put the bundle in the game folder')
    ap.add_argument('--dev-units', action='store_true',
                    help='DEV ONLY (FINDINGS 9H.52).  The author\'s dev rule: only LIB_ entries become units, and an object is an INSTANCE of one only when a LIB_ master exists for its base name.  Everything else becomes its own unique unit, keyed by its node index, so objects that share a name by accident never render as one another.  Roles, per-kind templates and collider edits still resolve from the AUTHOR\'s name; the unit paths and the bundle resources are generated, and the expanded list is written to build/dev_run_mod.json so the build is reproducible.  Names that overlap without a master are flagged, never merged.  The mod json can set build.dev_units instead.')
    ap.add_argument('--drop-oversized', action='store_true',
                    help="DEV ONLY, pairs with --dev-units.  A unit is ONE mesh block and every block the game ships uses 16-bit indices, so a mesh over 65,535 verts cannot become one (FINDINGS 9H.39).  Under the old kind grouping such an object was never built - the kind took its first node's mesh, so the big one silently drew as a sibling.  Per-node units force it and build_own_units refuses, correctly.  With this flag the oversized node unit is LEFT OUT, loudly, and the rest of the level still builds - the level lists it as an unresolved name, which is where those missing placements come from.  Split the object in Blender to fix it properly.")
    ap.add_argument('--force', action='store_true',
                    help='DEPRECATED: accepted for old command lines but does NOT bypass the '
                         'blend-newer guard.  Always use --export to build from the blend.')
    ap.add_argument('--offset', default=None, metavar='DX,DY,DZ',
                    help="forwarded to level_from_glb.py --offset: move every placement by this "
                         "vector, used to snap a quilt piece onto its cell grid")
    ap.add_argument('--filter', default=None, metavar='TEXT',
                    help='with --dev-units: build only the units whose KEY contains this text (a '
                         'bisect lever: --filter Cube builds just the walls, and the rest come out as '
                         'unresolved names in the level report instead of being placed)')
    ap.add_argument('--spawn-at', default=None, metavar='X,Y,Z',
                    help='forwarded to level_from_glb.py for a scratch level: put OUR '
                         'player_spawn_marker at these engine coordinates instead of at the centre '
                         'of the median floor tile.  Use it when the scene has its own spawn marker '
                         'object - the node\'s engine position is (x, -z, y) of its glTF '
                         'translation, which is what level_from_glb.py prints and the decoder dumps.')
    ap.add_argument('--spawn-at-node', default=None, metavar='NODE',
                    help='forwarded to level_from_glb.py for a scratch level: the same thing, but '
                         'read off that GLB node - the scene\'s own spawn marker object.  The mod '
                         'json\'s build.spawn_node is the default, so a scene with a spawn marker '
                         'needs no coordinates on the command line, and moving the marker in '
                         'Blender moves the spawn.')
    args = ap.parse_args()

    spec = json.loads(args.mod_json.read_text())
    build = spec.get('build')
    if not build:
        print('%s has no "build" block - see this script\'s docstring for the shape' % args.mod_json)
        return 1
    mod_dir = args.mod_json.resolve().parent
    glb = Path(args.glb).resolve() if args.glb else resolve(mod_dir, build['glb'])
    blend = resolve(mod_dir, build['blend']) if build.get('blend') else None
    skeleton = ROOT / build.get('skeleton',
                                'assets/exports-samples/samples/level_24abcdf4b1fb4d4a.level')
    own = build['own_units']
    blender = args.blender or build.get('blender') or 'blender'
    deploy_dir = Path(build.get('deploy_dir') or (DEFAULT_GAME / 'mods/bundles'))
    frame = build.get('mesh_frame', 'auto')
    name = spec['name']
    nav = build.get('nav') or {}
    nav_map_file = mod_dir / 'build' / 'nav_instances.json'
    camera = build.get('camera') or {}
    camera_map_file = mod_dir / 'build' / 'camera.json'

    level_res = next(r for r in spec['resources'] if r['type'] == 'level')
    # QUILT PIECES (FINDINGS 17.16).  A level named
    # `<env>_quilt_<shape>__<up>_<right>_<down>_<left>__<variant>` is a dungeon tile, and the four side
    # groups ARE its connectivity: one letter per cell, x = wall, e = through, i = entrance, o = exit, with
    # len(up) == len(down) and len(right) == len(left).  The name is checked here instead of trusted, and
    # spelled out, because "it is a hallway west-east with walls north-south" has to be readable in the
    # build log and not only in a file name.
    _q = re.match(r'^.*?([a-z0-9]+)_quilt_([a-z0-9_]+)__([a-z]+)_([a-z]+)_([a-z]+)_([a-z]+)__([A-Za-z0-9_]+)$',
                  level_res['path'])
    if _q:
        _env, _shape, _up, _right, _down, _left, _variant = _q.groups()
        _words = {'x': 'wall', 'e': 'through', 'i': 'entrance', 'o': 'exit'}

        def _side(label, cells):
            return '%s:%s' % (label, '+'.join(_words.get(c, c) for c in cells) or '-')

        print('quilt   : %s "%s" (%s)   N %s   E %s   S %s   W %s'
              % (_env, _shape, _variant, _side('', _up), _side('', _right),
                 _side('', _down), _side('', _left)))
        print('          a cell letter is one cell of that side: x wall, e through, i entrance, o exit')
        if not (len(_up) == len(_down) and len(_right) == len(_left)):
            print('          *** REFUSING the schema: len(up)==len(down) and len(right)==len(left) '
                  'is required (up=%d down=%d right=%d left=%d)'
                  % (len(_up), len(_down), len(_right), len(_left)))
            return 1

    level_out = mod_dir / level_res['source']
    unit_dir = mod_dir / next(r['source'] for r in spec['resources']
                              if r['type'] == 'unit').split('/')[0]

    print('mod     : %s  (%s)' % (name, args.mod_json))
    print('blend   : %s' % blend)
    print('glb     : %s' % glb)
    print('level   : %s  -> engine path %s' % (level_out, level_res['path']))
    print('units   : %d own kind(s) into %s' % (len(own), unit_dir))
    print('deploy  : %s' % ('(skipped)' if args.no_deploy else deploy_dir / name))

    # -- staleness guard -------------------------------------------------------
    if (blend and blend.exists() and glb.exists() and not args.export and not args.glb
            and blend.stat().st_mtime > glb.stat().st_mtime + 1):
        print('\nREFUSING: the .blend is NEWER than the GLB this build would read.')
        print('          blend  %s' % stamp(blend))
        print('          glb    %s' % stamp(glb))
        print('          What you are looking at in Blender is not what would be built.')
        print('          Re-run with --export (always build from the blend), or pass --glb <fresh'
              ' export>.')
        return 2

    # -- 1. export ------------------------------------------------------------
    # A HAND EXPORT LOSES EVERYTHING THE BUILDER KEYS ON (FINDINGS 9H.74): `gauntlet_unit` tags,
    # the mirror copies (with their signs) and the scatter-host markers.  Without them the mirrored
    # quadrants arrive baked into the base objects and a geometry-nodes host is placed as if it were
    # content - the plank stack - so a GLB with no tags is re-exported here through our own exporter.
    if not args.export and not args.glb and blend and blend.exists() and glb.exists():
        try:
            _js = read_glb(glb)
            _tagged = sum(1 for n in _js.get('nodes', [])
                          if (n.get('extras') or {}).get('gauntlet_unit'))
            _mirrors = sum(1 for n in _js.get('nodes', [])
                           if (n.get('extras') or {}).get('gauntlet_mirror'))
        except Exception:
            _tagged = _mirrors = 0
        # BOTH tests, because a .blend that was saved after an export run carries the unit tags but
        # still has its mirror MODIFIERS unapplied: judging by tags alone shipped a file with no
        # mirror copies at all, so every mirrored half was missing (FINDINGS 9H.76).
        if not _tagged or not _mirrors:
            print('export  : the GLB carries no gauntlet tags - it was exported by hand, not by\n'
                  '          blender_export_glb.py, so the mirror copies, the unit keys and the\n'
                  '          scatter-host markers are all missing.  Re-exporting through the pipeline.')
            args.export = True
    if args.export:
        if not blend or not blend.exists():
            print('--export needs build.blend to exist (%s)' % blend)
            return 1
        if not run([blender, '--background', blend, '--python',
                    HERE / 'blender_export_glb.py', '--', glb], 'export %s' % glb.name):
            return 1

    # -- 1b. GLB NODE OFFSETS -------------------------------------------------
    # Some mirror nodes are exported at the mirrored OBJECT origin, which for a NATIVE unit is a
    # fixed distance from where that unit's own origin expects them (the low wall: Blender
    # -0.3252 X / -4.0 Y).  Move them in the GLB; the fixer is idempotent (it records the spec in
    # the GLB's extras), so a fresh --export re-applies it and a build on a fixed GLB is a no-op.
    for spec_off in (spec['build'].get('glb_node_offsets') or []):
        if not isinstance(spec_off, dict) or spec_off.get('_comment'):
            continue
        off = spec_off.get('offset') or [0.0, 0.0, 0.0]
        fix_cmd = [sys.executable, HERE / 'fix_glb_node_offsets.py', glb,
                   '--match', str(spec_off.get('match') or ''),
                   '--offset=%s' % ','.join('%.6f' % float(v) for v in off)]
        if spec_off.get('mirror'):
            fix_cmd.append('--mirror')
        if spec_off.get('west'):
            fix_cmd.append('--west')
        if not run(fix_cmd, 'glb node offsets (%s)' % (spec_off.get('match') or '?')):
            return 1

    # -- 2. NAV collision map -------------------------------------------------
    # NAV_ proxy meshes are collision authoring, not visual content.  blender_nav_map.py
    # evaluates their modifiers and emits native invisible_walkable/blocker placements.
    if nav:
        if not blend or not blend.exists():
            print('nav     : build.nav needs the .blend (%s)' % blend)
            return 1
        # SHIP THE COLLISION UNITS, DO NOT REFERENCE EDITOR-ONLY RESOURCES (9H.124).
        # level_editor/invisible_walkable and unwalkable are native units but are not guaranteed
        # to be resident in the caves module; referencing their native names crashed the level
        # load.  Copy their exact unit bytes into our package and point the map at custom paths.
        for role in ('walkable', 'blocker'):
            src = Path(nav.get('%s_source' % role) or '')
            if not src.exists():
                print('nav     : missing %s source unit %s' % (role, src))
                return 1
            dst = unit_dir / ('units_' + nav['%s' % role].replace('/', '_') + '.unit')
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            print('nav     : %s -> %s' % (src.name, dst.name))
        if not run([blender, '--background', blend, '--python', HERE / 'blender_nav_map.py',
                    '--', nav_map_file, nav.get('walkable'), nav.get('blocker')],
                   'nav map %s' % nav_map_file.name):
            return 1

    # -- 2b. CAMERA NODES -----------------------------------------------------
    # The author's NAV_camera_node is an ENGINE CAMERA VOLUME, and it lives in the .blend.  Do
    # NOT re-export the whole GLB just to pick it up: that renumbers the realized instance nodes
    # and would rebuild the level on different unit keys.  The probe reads only the camera
    # anchors and the quilt's walkable AABB; level_from_glb writes them as native
    # gameobjects/room_marker/room_marker records with camera_marker=true (FINDINGS 9H.143).
    if camera:
        if not blend or not blend.exists():
            print('camera  : build.camera needs the .blend (%s)' % blend)
            return 1
        # KEEP THE LAST ANCHOR IF THE SCENE NO LONGER HAS ONE (2026-11-04).  A scene save that
        # drops NAV_camera_node would otherwise delete the deployed camera marker silently - the
        # probe would emit {"nodes": []} and the level would lose the record.  The camera is an
        # authoring decision, so preserve the previous map and SAY SO; to remove the marker,
        # delete build/camera.json (or remove the build.camera block).
        previous_camera = (camera_map_file.read_text()
                           if camera_map_file.exists() else None)
        if not run([blender, '--background', blend, '--python', HERE / 'blender_camera_map.py',
                    '--', camera_map_file], 'camera map %s' % camera_map_file.name):
            return 1
        try:
            probed = json.loads(camera_map_file.read_text())
        except Exception:
            probed = {}
        if not probed.get('nodes') and previous_camera:
            try:
                old = json.loads(previous_camera)
            except Exception:
                old = {}
            if old.get('nodes'):
                camera_map_file.write_text(previous_camera)
                print('camera  : the .blend has no NAV_camera_* node - keeping the last %d '
                      'anchor(s) from %s' % (len(old['nodes']), camera_map_file.name))
                print('          (delete %s to drop the camera marker)'
                      % camera_map_file.name)

    # -- 2. units -------------------------------------------------------------
    # PHYSICS BY ROLE: the config may name a template per role ("walkable", "collision", "none")
    # and per kind ("physics": {"Floor": "walkable"}); the object's NAME can override both with
    # `_walkable` / `_collision`.  A role selects which native unit the mesh is spliced into,
    # because a unit's collider IS the template's trailer (FINDINGS 9H.19/9H.20/9H.31).
    templates = spec['build'].get('templates') or {}
    physics = spec['build'].get('physics') or {}
    by_kind = spec['build'].get('templates_by_kind') or {}
    # COLLIDER EDITS (FINDINGS 9H.46): per kind, edit the template's physics blob IN PLACE.  `scale`
    # resizes the blob's distance words and `type` rewrites the shape word, both length-preserving so
    # the data table and the footer after the blob never move - which is what makes this safe where
    # removing bytes (the strip: route) crashed.  Read here, BEFORE the template loop below reuses the
    # name `spec` for a unit path.
    edits_by_kind = spec['build'].get('collider_edits') or {}
    # BOUNDING-BOX COLLISION (FINDINGS 9H.114, route 1): per kind, `auto` or dx,dy,dz.  The
    # unit builder turns it into a record-scale MULTIPLIER M = (desired - 0.05)/hull plus a
    # 1/M mesh pre-scale, and writes build/collision_scales.json for the level stage.
    boxes_by_kind = spec['build'].get('collision_boxes') or {}

    def resolve_template(path: str) -> str:
        """A template spec as build_own_units.py wants it: an absolute path, or strip:ABS."""
        if path.startswith('strip:'):
            inner = Path(path.split(':', 1)[1])
            return 'strip:%s' % (inner if inner.is_absolute() else (HERE / inner))
        rp = Path(path)
        return str(rp if rp.is_absolute() else (HERE / rp))
    # ----------------------------------------------------------------------------------------
    # DEV UNITS (FINDINGS 9H.52).  The author's dev rule, in one place and shared with the level
    # and unit builders: ONLY `LIB_` entries become units, and an object is an INSTANCE of one
    # only when a `LIB_` master exists for its base name.  Everything else becomes its own unique
    # unit, keyed by its node index, so two objects that share a name by accident never render as
    # one another - which is what the "51 of 52 node(s) use a DIFFERENT mesh than this unit is
    # built from" warning was about.  Roles, per-kind templates and collider edits still resolve
    # from the AUTHOR's name (dev_key_base); only the unit PATH is per node.  The expanded list and
    # its resources are written to build/dev_run_mod.json, which the bundle step then uses.
    # ----------------------------------------------------------------------------------------
    dev = args.dev_units or bool(build.get('dev_units'))
    # THE SAME NAME FILTER IN BOTH STAGES.  `--ignore SUBSTR` is passed to level_from_glb below, but
    # the DEV EXPANSION above it runs dev_kind_map in THIS process, against level_from_glb's default
    # list.  A config that excludes author-only nodes (build.ignore_nodes) therefore had those nodes
    # left out of the level and still built as units - 4 spare door blocks shipped at 33 KB each.
    # Adding the substrings to the shared list makes both stages agree.
    for ignore in (build.get('ignore_nodes') or []):
        spec_ig = str(ignore).strip()
        if spec_ig and spec_ig.lower() not in [s.lower() for s in
                                               level_from_glb.IGNORE_NAME_SUBSTRINGS]:
            level_from_glb.IGNORE_NAME_SUBSTRINGS.append(spec_ig)
    bundle_json = args.mod_json
    if dev:
        if not glb.exists():
            print('--dev-units needs the GLB to exist (%s)' % glb)
            return 1
        js = read_glb(glb)
        dmap = dev_kind_map(js)
        tagged = dev_unit_tags(js)
        master_keys = {(js['nodes'][i].get('extras') or {}).get('gauntlet_unit')
                       for i in tagged
                       if (js['nodes'][i].get('extras') or {}).get('gauntlet_master')}
        # an orphaned master has no node in the map, so it is not one of the units being built
        masters = sorted({k for k in master_keys if k and k in set(dmap.values())})
        order, seen = [], set()
        for key in dmap.values():
            if key not in seen:
                seen.add(key)
                order.append(key)
        cfg = {u['base']: u for u in own}
        if args.filter:
            # A BISECT LEVER: keep only the keys the filter names, so one launch can answer "is it the
            # walls or the bones?" without editing the scene.  The placement the level cannot resolve is
            # reported as unresolved and dropped, which is exactly what a partial build should do.
            order = [k for k in order if args.filter in k]
            print('filter  : %d unit key(s) match %r' % (len(order), args.filter))
        first_path = next((r['path'] for r in spec['resources'] if r['type'] == 'unit'),
                          'units/custom/%s' % name)
        dev_dir = first_path.rsplit('/', 1)[0]
        # OVERSIZED NODES (FINDINGS 9H.39).  Checked on the node that will SUPPLY the mesh -
        # a kind's LIB_ master when it has one, else the node itself - because that is what
        # build_own_units would build and refuse on.
        LIMIT = 65535
        key_node = {}
        for i, node in enumerate(js.get('nodes', [])):
            if i not in dmap:
                continue
            k = dmap[i]
            lib = node.get('name', '')[:4].upper() == 'LIB_'
            if k not in key_node or (lib and not key_node[k][1]):
                key_node[k] = (i, lib)
        dropped = []
        for k in list(order):
            i, _lib = key_node.get(k, (None, False))
            if i is None:
                continue
            node = js['nodes'][i]
            tot = sum(int(js['accessors'][pr['attributes']['POSITION']]['count'])
                      for pr in js['meshes'][node['mesh']]['primitives'])
            if tot <= LIMIT:
                continue
            if not args.drop_oversized:
                print('dev     : *** %s exports %d verts - over the %d a single mesh block may'
                      ' hold (FINDINGS 9H.39).  Split it in Blender, or re-run with'
                      ' --drop-oversized to leave it out and build the rest.' % (k, tot, LIMIT))
                return 1
            dropped.append((k, tot))
            order.remove(k)
        expanded, resources, flagged = [], [], {}
        for key in order:
            base = dev_key_base(key)
            # A LIB_ kind keeps its curated entry (unit path + template).  A node with no master
            # gets a path of its own, and every policy question is asked of the author's name.
            entry = cfg.get(key) or (cfg.get(base) if key in masters else None)
            path = entry['unit'] if entry else '%s/%s' % (dev_dir, dev_unit_slug(key))
            if entry is not None and not entry.get('template'):
                # A NATIVE ENTRY (9H.51): the level references the GAME's own unit by name - nothing is
                # built and nothing is shipped, so the unit arrives with its own mesh, its own MATERIAL
                # and its own collider.  That is what a `LIB_` naming a game asset wants: a copy of it
                # has our generic material (and renders untextured), the game's own has its texture.
                expanded.append({'base': key, 'unit': path, '_dev': 'NATIVE game unit'})
                print('native  : %-34s -> %s' % (key, path))
                continue
            if entry is not None and not entry.get('template'):
                # A NATIVE ENTRY (9H.51): the level references the GAME's own unit by name - nothing is
                # built and nothing is shipped, so the unit arrives with its own mesh, its own MATERIAL
                # and its own collider.  That is what a `LIB_` naming a game asset wants: a copy of it
                # has our generic material (and renders untextured), the game's own has its texture.
                expanded.append({'base': key, 'unit': path, '_dev': 'NATIVE game unit'})
                print('native  : %-34s -> %s' % (key, path))
                continue
            if entry is not None and not entry.get('template'):
                # A NATIVE ENTRY (9H.51): the level references the GAME's own unit by name - nothing is
                # built and nothing is shipped, so the unit arrives with its own mesh, its own MATERIAL
                # and its own collider.  That is what a `LIB_` naming a game asset wants: a copy of it
                # has our generic material (and renders untextured), the game's own has its texture.
                expanded.append({'base': key, 'unit': path, '_dev': 'NATIVE game unit'})
                print('native  : %-34s -> %s' % (key, path))
                continue
            role = physics.get(base, 'none')          # role_of's own default: the config, else none
            tpl = entry.get('template') if entry else None
            if tpl is None and base in by_kind:
                tpl = resolve_template(by_kind[base])
            if tpl is None:
                tpl = templates.get(role) or templates.get('none')
            if tpl is None:
                print('dev     : *** no template for %s - the mod json needs build.templates' % key)
                return 1
            expanded.append({'base': key, 'unit': path, 'template': tpl,
                             '_dev': 'LIB_ master kind' if key in masters
                                     else 'unique - no LIB_ master for %s' % base})
            resources.append({'type': 'unit', 'path': path,
                              'source': 'units/%s.unit' % path.replace('/', '_')})
        flagged = dev_name_overlaps(dmap, set(masters))
        # the per-kind levers, re-keyed onto the dev keys.  THE POLICY NAME IS base_name(dev_key),
        # not dev_key: a dev key for a numbered variant is 'Plank.001', and the config's per-kind
        # entry is 'Plank'.  Without the base_name step a box/template/role authored for 'Plank'
        # silently missed every numbered plank (measured 2026-11-02).
        def _policy_key(k: str) -> str:
            """The config key a dev key resolves to: base name, and the mirror/bake suffix off.

            Two suffixes are conventions, not identities: `.001`/`#326` (Blender) and `_mirror`
            (the baked reflection variants, including `_mirror_x`/`_y`/`_xy`).  A box/template/role
            authored for `Plank` must reach `Plank.001_mirror` as well, or half the quilt is left
            out.
            """
            b = base_name(dev_key_base(k))
            for suffix in ('_mirror_xy', '_mirror_x', '_mirror_y', '_mirror'):
                if b.endswith(suffix):
                    b = base_name(b[:-len(suffix)])
                    break
            return b
        physics = {k: physics[_policy_key(k)] for k in order if _policy_key(k) in physics}
        by_kind = {k: by_kind[_policy_key(k)] for k in order if _policy_key(k) in by_kind}
        edits_by_kind = {k: edits_by_kind[_policy_key(k)] for k in order
                         if _policy_key(k) in edits_by_kind}
        boxes_by_kind = {k: boxes_by_kind[_policy_key(k)] for k in order
                         if _policy_key(k) in boxes_by_kind}
        own = expanded
        spec = dict(spec)
        # BOTH halves of the expansion go in: the resources are what the bundle reads, and
        # the own_units list is what a rebuild would use - a json with the generated
        # resources but the ORIGINAL own_units is not reproducible, which is the point
        # of writing it at all.  A fresh build dict, so the loaded config is not mutated.
        spec['build'] = dict(spec['build'], own_units=expanded)
        # KEEP EVERYTHING THAT IS NOT A UNIT.  This used to rebuild the list as level + units, which
        # silently dropped textures and materials - the bundle shipped without them and the level's
        # material override pointed at a resource that was not there (FINDINGS 9H.82).
        # THE ORIENTED COLLISION PROXIES ARE UNITS BUT NOT DEV KINDS: keep any resource whose
        # path carries `collision_`, so the two zero-area proxy units survive the expansion.
        spec['resources'] = [r for r in spec['resources']
                             if r['type'] != 'unit' or 'collision_' in r.get('path', '')] \
                            + resources
        if nav:
            for role in ('walkable', 'blocker'):
                spec['resources'].append({
                    'type': 'unit',
                    'path': nav[role],
                    'source': 'units/units_' + nav[role].replace('/', '_') + '.unit',
                })
        # BESIDE the real one, not in build/: mod_bundle_builder.py resolves every R source
        # relative to the json's OWN directory, so a copy one level down would look
        # for units/ and the .level in the wrong place and fail on the first one.
        dev_json = mod_dir / 'dev_run_mod.json'
        dev_json.parent.mkdir(parents=True, exist_ok=True)
        dev_json.write_text(json.dumps(spec, indent=2) + '\n')
        bundle_json = dev_json
        print('dev     : %d unit(s) = %d LIB_ master unit(s) + %d unique node(s); the expanded mod json'
              ' is %s' % (len(own), len(masters), len(own) - len(masters), dev_json))
        if dropped:
            print('dev     : %d node unit(s) LEFT OUT as oversized - they will NOT be placed:' % len(dropped))
            for k, tot in dropped:
                print('             %-30s %7d verts - split it in Blender (9H.39)' % (k, tot))
        if flagged:
            print('dev     : *** %d name(s) overlap and have NO LIB_ master - every one of those'
                  ' nodes is placed as its own unit (give the kind a LIB_ master to instance it):'
                  % len(flagged))
            for k in sorted(flagged):
                print('             %-30s %d node(s)' % (k, flagged[k]))

    # THE COLLIDER OFFSET FILE (FINDINGS 9H.41).  A unit's collider is the template's and is
    # anchored on the TEMPLATE's mesh box, so build_own_units.py moves our mesh onto it - and the
    # level has to be told, or the whole level would sit displaced by those vectors.  One file, two
    # readers, and it is deleted up front so a stale entry from an earlier build can never be
    # reused: each build_own_units run merges in the kinds it built.
    offsets_file = mod_dir / 'build' / 'unit_offsets.json'
    if offsets_file.exists():
        offsets_file.unlink()
    # BBOX COLLISION SIDE-CAR (FINDINGS 9H.114): unit path -> the record-scale MULTIPLIER M that
    # turns the template hull into the authored box.  Deleted up front for the same reason as the
    # offsets: a stale entry from an earlier build must never be reused.
    collision_scales_file = mod_dir / 'build' / 'collision_scales.json'
    if collision_scales_file.exists():
        collision_scales_file.unlink()
    # THE RUNTIME COLLISION DATA FILE.  A `build.collision` block writes it AFTER the grid
    # snap, so a stale file from the previous level must not survive a failed build: the mod
    # would then spawn collision for a level that no longer exists.  Deleted up front, and
    # written only when the whole build reaches the collision step.
    collision_lua_file = collision_lua_target(build, mod_dir, level_res['path'])
    if collision_lua_file and collision_lua_file.exists():
        collision_lua_file.unlink()
        print('collision: removed stale %s' % collision_lua_file)
    built_paths = []                       # the units THIS build actually built (see --built-unit)
    for u in own:
        # A KIND WITH NO TEMPLATE IS A NATIVE UNIT: the level references the GAME'S OWN resource
        # by hash, nothing is built and nothing is shipped, so the engine instances the game's
        # mesh, its material and its collider.  `gameobjects/crests/super_jump_plate` is the first
        # of these on the Lost Mine level.
        if not u.get('template'):
            print('\n=== kind %-24s -> NATIVE %s   (not built, not shipped)'
                  % (u['base'], u['unit']))
            continue
        built_paths.append(u['unit'])
        tpl = Path(u['template'])
        tpl = tpl if tpl.is_absolute() else (HERE / tpl)
        # `*` is the fallback for units this build GENERATES rather than names: dev-unit expansion
        # turns LIB_ masters and their nodes into paths like `.../plank_011` that no static
        # `resources` entry lists, so a per-path map silently misses them (measured: 0 of 15 units
        # got a footer with a path-only map).  Native units cannot be caught by this: they have no
        # template and `continue` above, so nothing native is ever rebound.
        _um = build.get('unit_materials') or {}
        mat_for_unit = _um.get(u['unit']) or _um.get('*')
        cmd = [sys.executable, HERE / 'build_own_units.py', glb, tpl,
               '%s=%s' % (u['base'], u['unit']), '--out', unit_dir,
               '--mesh-frame=%s' % frame, '--offsets=%s' % offsets_file,
               '--collision-scales-out=%s' % collision_scales_file]
        # NOTE: build_own_units.py has no --ignore flag (its argv is a list of BASE=PATH specs).
        # A node filtered out of the LEVEL is still a LIB_ kind here, but the config maps those
        # kinds to NATIVE units, so no geometry is built for them and the bundle is unaffected.
        # NORMALIZED UNIT ORIGINS (2026-11-03): the level is a direct map of the GLB instances
        # relative to LEVEL_ROOT.  Do NOT move each unit's mesh onto its template's collider box;
        # that shift is what forced the level to subtract a rotated/scaled offset and split the
        # mirrored planks.  The unit keeps the GLB object's own origin, so the record needs only
        # the instance transform.  Collision templates remain the shared .unit resources.
        if build.get('normalize_unit_origins'):
            cmd.append('--no-collider-shift')
        # THE MESH-BLOCK STRING CAN BE PER UNIT.  `build.mesh_material` is the global swatch name (every
        # plank wears the wood), but a kind that keeps its NATIVE material must name the swatch THAT
        # material registers, or the lookup misses even though the footer is right.  The water is the
        # case: its material (blocks/d01_caves/water/caves_water_4c_4c_01, 376 B) carries thin
        # `m_caves_water_01` = 0x96db8932, so a unit labelled m_duckomp_wood resolved to nothing and drew
        # the missing-texture fallback.
        _mesh_names = build.get('unit_mesh_material') or {}
        mesh_name = _mesh_names.get(u['unit']) or build.get('mesh_material')
        if mesh_name:
            # the material NAME the mesh block carries - what the renderer resolves
            cmd.append('--material-name=%s' % mesh_name)
        if mat_for_unit:
            # the material binds through the unit footer, so it is set while the unit is built
            cmd.append('--bind-material=%s=%s' % (u['base'], mat_for_unit))
        if dev:
            cmd.append('--dev-units')
        # MARKER-ONLY RULE: in the oriented-proxy route the level records are the only
        # colliders.  Every visual unit is forced to the no-collision trailer, even if its name
        # carries `_walkable`/`_collision` or the config maps a role to a collider.
        if str((build.get('collision') or {}).get('mode', 'none')).lower() in ('proxy', 'units'):
            cmd.append('--force-none')
        for role, path in templates.items():
            # `strip:PATH` is a template spec, not a path: resolve only the inner path.
            # NOT `spec`: that name is the mod json's config dict, and this loop is in the same
            # scope - assigning to it left the dict replaced by a string for every later stage
            # (it is what crashed the materials stage at 673 the first time it ran).
            if path.startswith('strip:'):
                inner = Path(path.split(':', 1)[1])
                tpl_spec = 'strip:%s' % (inner if inner.is_absolute() else (HERE / inner))
            else:
                rp = Path(path)
                tpl_spec = str(rp if rp.is_absolute() else (HERE / rp))
            cmd.append('--physics-template=%s=%s' % (role, tpl_spec))
        for base, role in physics.items():
            cmd.append('--physics=%s=%s' % (base, role))
        # PER-KIND TEMPLATES (FINDINGS 9H.45): a kind can name its own template instead of its
        # role's, which is how a solid prop gets one of the game's box colliders while the floors
        # keep the flat patch - until a blob can be written for an exact match.
        for base, path in by_kind.items():
            cmd.append('--template=%s=%s' % (base, resolve_template(path)))
        # ... and the blob edits that turn that template's compiled collider into the one wanted.
        for base, ops in edits_by_kind.items():
            cmd.append('--collider-edit=%s=%s'
                       % (base, ','.join('%s:%s' % (k, v) for k, v in sorted(ops.items()))))
        # BOUNDING-BOX COLLISION (FINDINGS 9H.114): `auto` uses the mesh's own bbox, a list is
        # the wanted extents in engine units.  build_own_units turns it into the record scale
        # and the inverse mesh pre-scale, and writes collision_scales.json for the level stage.
        cb = boxes_by_kind.get(u['base'])
        if cb is not None:
            tsz = None
            z_mode = 'center'
            if isinstance(cb, dict):
                tsz = cb.get('template_size')
                z_mode = cb.get('z', 'center')
                size = cb.get('size', 'auto')
            else:
                size = cb
            if isinstance(size, (list, tuple)):
                box_arg = ','.join('%g' % float(v) for v in size)
            else:
                box_arg = str(size)
            cmd.append('--collision-box=%s' % box_arg)
            if tsz:
                cmd.append('--collision-template-size=%s'
                           % ','.join('%g' % float(v) for v in tsz))
            if z_mode != 'center':
                cmd.append('--collision-z=%s' % z_mode)
            print('collision: %s -> box %s%s%s' %
                  (u['base'], box_arg,
                   ' (template hull %s)' % tsz if tsz else '',
                   ' z=%s' % z_mode if z_mode != 'center' else ''))
        if not run(cmd, 'unit %s  (template %s)' % (u['base'], tpl.name)):
            return 1

    # -- 2a-bis. footer material, stamped on EVERY unit we built --------------
    # `--bind-material` reaches build_own_units keyed by the unit's BASE name, and dev-unit
    # expansion generates instances (`Plank.002`, `..._node1449`) whose base does not resolve to
    # the one it was given - measured: 4 of 15 shipped units got the footer, 11 kept the template's
    # native material and would have rendered as caves rock next to wooden neighbours.  Stamping
    # here is unconditional and length-preserving (an 8-byte overwrite at [-16:-8] inside the
    # 32-byte footer), so it cannot corrupt a unit, and it runs over the directory build_own_units
    # just wrote - never over a template.
    footer_material = build.get('footer_material')
    if footer_material:
        from bundle_tools import murmur_hash64 as _m64                     # noqa: E402
        want = _m64(footer_material)
        stamped = 0
        skip = [s.lower() for s in (build.get('footer_exclude') or [])]
        # THE NAV UNITS ARE NATIVE COLLISION TEMPLATES SHIPPED VERBATIM.  Their footer hash is
        # the unit's own material binding; stamping the level's wood material onto the blocker
        # box would make the invisible collision proxy draw as our wood, and the byte-for-byte
        # native collision unit would no longer be byte-for-byte native (9H.124).
        nav_files = set()
        if nav:
            for role in ('walkable', 'blocker'):
                nav_files.add('units_' + nav[role].replace('/', '_') + '.unit')
        for f in sorted(unit_dir.glob('*.unit')):
            if f.name in nav_files:
                continue
            # A UNIT THAT MUST KEEP ITS OWN MATERIAL IS EXCLUDED BY NAME.  The global stamp is right for
            # the bulk (every plank wears the wood), but some kinds are OUR units built from the author's
            # mesh and still need the GAME's material - the water is the case that exposed it:
            # `LIB_caves_water_4c_4c_01` is built from the author's own mesh (9H.73) yet drew wood,
            # because this pass rewrote its footer.  Excluded units keep whatever --bind-material set.
            if any(s in f.stem.lower() for s in skip):
                continue
            blob = bytearray(f.read_bytes())
            if len(blob) < 32:
                continue
            if struct.unpack_from('<Q', blob, len(blob) - 16)[0] != want:
                struct.pack_into('<Q', blob, len(blob) - 16, want)
                f.write_bytes(bytes(blob))
                stamped += 1
        print('\n=== footer material %s (0x%016x) stamped on %d unit(s)' %
              (footer_material, want, stamped))

    # -- 2b. materials --------------------------------------------------------
    # THE MATERIAL IS A BUILD PRODUCT, NOT A FILE SOMEONE LEFT IN build/ (2026-11-01).  This stage
    # did not exist, so `build/materials/*.material` was whatever the last manual run wrote - and
    # the last manual run was the no-remap CONTROL, which ships the cloned native material
    # byte-for-byte, i.e. a material that binds the TEMPLATE's textures and not ours.  A material
    # that binds textures the package does not contain renders magenta exactly like a material that
    # fails to resolve, so that control could not distinguish the two, and every later "remap" run
    # re-shipped the same unmodified file.  The freeze below is what makes that impossible:
    #   * the texture manifest is re-dumped whenever the .blend is newer than it;
    #   * build_materials.py always runs, so the patches are applied or the build stops;
    #   * every shipped material is then RE-READ and its diffuse/normal entries must point at
    #     textures this bundle actually ships.
    # RECORD THE NODE -> UNIT MAPPING BEFORE THE MATERIAL STAGE.  dump_textures.py uses this map to
    # tell a native LIB_ copy (exclude) from the author's custom LIB_ master (include, e.g. the
    # chain).  Writing it after the units made the material stage read last build's map.
    try:
        import json as _json
        _map = mod_dir / 'build' / 'unit_map.json'
        _map.parent.mkdir(parents=True, exist_ok=True)
        _map.write_text(_json.dumps({u['base']: u['unit'] for u in own}, indent=2) + '\n')
    except Exception as exc:
        print('units   : (could not record build/unit_map.json: %s)' % exc)
    wants_material = bool(build.get('material_clone')) or any(
        r.get('type') == 'material' for r in (spec.get('resources') or []))
    if wants_material:
        tex_manifest = mod_dir / 'build' / 'textures.json'
        tex_dir = mod_dir / 'build' / 'textures'
        tex_stale = (not tex_manifest.exists()
                     or (blend and blend.exists()
                         and blend.stat().st_mtime > tex_manifest.stat().st_mtime + 1))
        if tex_stale:
            if not blend or not blend.exists():
                print('materials: %s is missing and there is no build.blend to dump it from'
                      % tex_manifest)
                return 1
            tex_dir.mkdir(parents=True, exist_ok=True)
            if not run([blender, '--background', blend, '--python', HERE / 'dump_textures.py',
                        '--', tex_dir, tex_manifest], 'textures %s' % tex_manifest.name):
                return 1
        else:
            print('\n=== textures %s (up to date with the .blend)' % tex_manifest.name)
        if not run([sys.executable, HERE / 'build_materials.py', args.mod_json],
                   'materials of %s' % name):
            return 1
        # THE GUARD.  Read what was written, not what the writer says it wrote.
        from build_materials import DIFFUSE_THIN, NORMAL_THIN, find_entry_value  # noqa: E402
        from bundle_tools import murmur_hash64                                    # noqa: E402
        shipped_tex = {r['path']: murmur_hash64(r['path']) for r in (spec.get('resources') or [])
                       if r.get('type') == 'texture'}
        by_name = {h: p for p, h in shipped_tex.items()}
        for res in [r for r in (spec.get('resources') or []) if r.get('type') == 'material']:
            src = mod_dir / res['source']
            if not src.exists():
                print('materials: %s is declared in the mod json but %s does not exist'
                      % (res['path'], src))
                return 1
            blob = src.read_bytes()
            tex_count = struct.unpack_from('<I', blob, 4)[0]
            swatch = build.get('material_swatch') or {}
            if swatch:
                # SWATCH MODE (FINDINGS 9H.100).  The repaint targets a named texture hash INSIDE a
                # material SET, so the FIRST thin-hash entry is not the one that changed - the
                # find_entry_value() check below would read a different swatch and refuse a correct
                # build.  Prove instead that every texture this bundle ships is referenced by the
                # material blob, which is what "its textures are in the package" actually means.
                missing = [p for p, h in sorted(shipped_tex.items())
                           if struct.pack('<Q', h) not in blob]
                if missing:
                    print('materials: REFUSING - %s does not reference every shipped texture:\n'
                          '             %s\n'
                          '          Set build.material_no_remap to false so build_materials.py\n'
                          '          repoints the swatch entries at the shipped maps.'
                          % (res['path'], '\n             '.join(missing)))
                    return 1
                for slot, old in sorted(swatch.items()):
                    print('materials: %-14s %-11s repainted swatch 0x%016x'
                          % (res['path'], slot, int(str(old), 16)))
                continue
            bad = []
            for slot, thin in (('diffuse_map', DIFFUSE_THIN), ('normal_map', NORMAL_THIN)):
                tex_hash, where = find_entry_value(blob, thin, tex_count)
                if tex_hash is None:
                    continue
                if tex_hash not in by_name:
                    bad.append('%s -> 0x%016x (not a resource in this bundle)' % (slot, tex_hash))
            if bad:
                print('materials: REFUSING - %s binds textures this package does not ship:\n'
                      '             %s\n'
                      '          A material whose textures are missing draws magenta exactly like a\n'
                      '          material that does not resolve, which is the trap this guard exists\n'
                      '          for (FINDINGS 9H.89).  Set build.material_no_remap to false so\n'
                      '          build_materials.py repoints the entries at the shipped maps.'
                      % (res['path'], '\n             '.join(bad)))
                return 1
            for slot, thin in (('diffuse_map', DIFFUSE_THIN), ('normal_map', NORMAL_THIN)):
                tex_hash, _w = find_entry_value(blob, thin, tex_count)
                if tex_hash is not None:
                    print('materials: %-14s %-11s binds %s' % (res['path'], slot, by_name[tex_hash]))

    # -- 3. level -------------------------------------------------------------
    cmd = [sys.executable, HERE / 'level_from_glb.py', glb, skeleton, level_out, '--scratch']
    if dev:
        cmd.append('--dev-units')
    # AUTHOR-ONLY NODES (build.ignore_nodes).  A Blender collection that is excluded from the
    # view layer is still written to the GLB by the exporter, so a palette of spare props parked
    # at the scene origin lands INSIDE a quilt piece's cell box and is placed as real content.
    # `--ignore SUBSTR` is level_from_glb's own filter (the author's `throwaway` marker uses the
    # same list); the config names the substrings instead of renaming the author's objects.
    for ignore in (build.get('ignore_nodes') or []):
        if str(ignore).strip():
            cmd += ['--ignore', str(ignore).strip()]
    if dev and args.filter:
        cmd.append('--own-only')
    if args.offset:
        cmd += ['--offset', args.offset]   # a partial build places only what it ships
    # FLOOR ANCHOR (quilt.floor_at).  A quilt piece is placed at a cell corner, so the surface
    # the party enters on has to be at the level origin's height.  `"root"` means "LEVEL_ROOT's
    # own height" (0 when LEVEL_ROOT is not exported / sits at the origin); a number is used
    # verbatim.  level_from_glb resolves the piece's MAIN floor (most floor tiles) and shifts
    # everything - placements, proxies and the spawn - so that floor lands on this height.
    # (The origin is read further down, next to the cull box that also uses it.)
    floor_target = None
    for u in own:
        cmd += ['--own-unit', '%s=%s' % (u['base'], u['unit'])]
        # NATIVELY-REFERENCED KINDS (FINDINGS 9H.51).  An own_unit with no template is not built
        # at all: the level references the GAME's own unit, whose mesh is already in the engine
        # frame, so a node rotation that exists only to compensate the AUTHOR's mesh frame is
        # applied TWICE and the prop renders ~90 degrees off - which is what the jump plate did in
        # game.  `rotation_fix` (Q: native unit mesh -> the author's node mesh) is that
        # compensation, measured from the two vertex sets by check_native_unit_frame.py.
        rf = u.get('rotation_fix')
        if rf:
            cmd += ['--rotation-fix',
                    '%s=%s' % (u['unit'], ','.join('%.6f' % float(v) for v in rf))]
            print("                  rotation fix %-24s %s   (native unit: its mesh is the game's)"
                  % (u['base'], [round(float(v), 4) for v in rf]))
    if nav:
        cmd += ['--nav-map', str(nav_map_file)]
    if camera:
        cmd += ['--camera-map', str(camera_map_file)]
    for unit_path, axis in (spec['build'].get('native_mirror_fix') or {}).items():
        if unit_path.startswith('_'):
            continue                      # `_comment` documentation keys are not units
        cmd += ['--native-mirror-fix', '%s=%s' % (unit_path, axis)]

    # NATIVE UNIT CORRECTIONS (2026-11-04).  A native unit's mesh is the game's own, so its pivot
    # and its scale can differ from the author's GLB mesh: caverock_floor_4c_4c is corner-anchored
    # while the author's tile is centred, and the imported jaw meshes are ~1.87x the native ones
    # with the node scale stacked on top.  Merge the config maps into the two files the level
    # already consumes: unit_offsets is SUBTRACTED from the placement (record()), and
    # collision_scales MULTIPLIES the record scale.
    def merge_native_map(path: Path, extra: dict):
        data = {}
        if path.exists():
            try:
                data = json.loads(path.read_text())
            except Exception:
                data = {}
            if isinstance(data, dict) and 'units' in data:
                data = data['units']
        data.update({k: v for k, v in (extra or {}).items() if not k.startswith('_')})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1) + '\n')
        return len(data)

    n_off = merge_native_map(offsets_file, build.get('native_offsets'))
    n_scl = merge_native_map(collision_scales_file, build.get('native_scales'))
    if n_off or n_scl:
        print('native  : %d origin offset(s), %d scale correction(s) merged for the level'
              % (n_off, n_scl))

    cmd += ['--unit-offsets', str(offsets_file)]
    # BBOX COLLISION (FINDINGS 9H.114): the unit builder wrote the record scale each box needs;
    # the level stage replaces every placement's scale with it (the mesh was pre-scaled by the
    # inverse, so the visible level does not move).
    if collision_scales_file.exists():
        cmd += ['--collision-scales', str(collision_scales_file)]
    # THE PIECE'S OWN CELLS (FINDINGS 9H.62).  auto_scale: "cull" keeps only the placements inside
    # the box the quilt name declares and drops the rest (a prop palette parked beside the hall, a
    # reference rig).  fill/fit rescale instead, see snap_level_to_grid below.
    quilt = build.get('quilt') or {}
    # THE LEVEL ORIGIN COMES FROM THE SCENE (the marker root), and BOTH the cull box and the scaling
    # pivot use it.  A piece is authored about that marker; the content's own bounding box is not the
    # origin and anchoring on it is what threw the hall 85 units sideways (9H.70).
    origin_node = quilt.get('origin_node', 'LEVEL_ROOT')
    origin = level_origin(glb, origin_node, 0 if str(frame) == 'engine' else 90) if quilt else None
    if origin is not None:
        print('grid    : level origin = %s at engine (%.3f, %.3f, %.3f)'
              % (origin_node, origin[0], origin[1], origin[2]))
    # FLOOR ANCHOR (quilt.floor_at).  Runs HERE, where `origin` exists: the piece's MAIN floor
    # is moved onto LEVEL_ROOT's own height, so a room authored with its floor off the root
    # still meets the neighbouring cells.  `"root"` = LEVEL_ROOT's z; a number is used verbatim.
    _floor_spec = quilt.get('floor_at')
    if _floor_spec not in (None, False, '', 0):
        floor_target = (float(origin[2]) if origin is not None else 0.0) \
            if str(_floor_spec).strip().lower() == 'root' else float(_floor_spec)
        cmd += ['--floor-at', '%g' % floor_target]
        print('floor   : the piece\'s MAIN floor will be placed at z %+.3f (%s)'
              % (floor_target, 'LEVEL_ROOT' if str(_floor_spec).strip().lower() == 'root'
                 else 'quilt.floor_at'))
    # ORIENTED COLLISION PROXIES: build the two zero-area units and the PRE-grid placement
    # map before the level is written.  The records go through the same snap as the level,
    # so a yawed rail/stair step gets an exact collider (unlike spawn_box's AABB).
    proxy_map = None
    if str((build.get('collision') or {}).get('mode', 'none')).lower() in ('proxy', 'units'):
        ok, proxy_map = build_collision_proxies(glb, level_res['path'], mod_dir, build,
                                                frame, quilt, origin, unit_dir)
        if not ok:
            return 1
        pcfg = (build.get('collision') or {}).get('proxy') or {}
        for key in ('walkable_unit', 'blocker_unit'):
            p = pcfg.get(key)
            if p and p not in built_paths:
                built_paths.append(p)
    if str(quilt.get('auto_scale', 'none')).startswith('cull'):
        cmd += ['--quilt-cull', '%gx%g,%g' % (float(quilt.get('cells_ns', 1)),
                                              float(quilt.get('cells_ew', 1)),
                                              float(quilt.get('cell_units', 16)))]
        cmd += ['--quilt-cull-bounds', str(quilt.get('cull_bounds', 'symmetric'))]
        for keep in quilt.get('keep_outside') or []:
            cmd += ['--quilt-keep', str(keep)]
        if origin is not None:
            cmd += ['--quilt-origin=%.4f,%.4f' % (origin[0], origin[1])]
    cmd += ['--mesh-frame', frame]
    if frame != 'auto':
        # the placements' frame must agree with the meshes' or the orientation check treats the
        # export as mixed and skips itself (see FINDINGS 9H.55)
        cmd += ['--placements-frame', frame]          # the UNITS get it, so the LEVEL must agree (9H.37/9H.42):
                                            # a scene whose flat meshes vote the wrong way otherwise
                                            # detects a different frame from the one the units were
                                            # built in, and every rotation comes out flipped.
    if proxy_map:
        cmd += ['--proxy-map', str(proxy_map)]
    for unit, mat in sorted((build.get('unit_materials') or {}).items()):
        cmd += ['--unit-material', '%s=%s' % (unit, mat)]
    # WHICH UNITS THIS BUILD ACTUALLY BUILT.  The level writer used to infer "ours" from corpus
    # membership, and a native path missing from that cache was therefore treated as OURS and given
    # our material.  Measured: the dragon jaw's two records carried 0xa7303f91a211e285 while its NATIVE
    # unit names `m_caves_dragon_bones` (thin 0x7e367da6) - our material registers 0xc8957b79, so the
    # lookup failed and the jaw drew magenta.  Passing the built set removes the inference entirely.
    for p in built_paths:
        cmd += ['--built-unit', p]
    if build.get('default_material'):
        cmd += ['--default-material', str(build['default_material'])]
    # SPAWN POSITION.  `build.spawn_at` is the config form of --spawn-at ("X,Y,Z" or "X,Y,floor":
    # the z token `floor` means the piece's MAIN floor, resolved after the floor anchor).  It
    # wins over a marker node, because `--spawn-at-node` matches by BASE name and a family of
    # numbered tiles collapses onto the first one - the reason a floor tile could not be named.
    spawn_at_spec = args.spawn_at or build.get('spawn_at')
    if spawn_at_spec:
        cmd += ['--spawn-at', str(spawn_at_spec)]
    spawn_node = None if spawn_at_spec else (args.spawn_at_node or build.get('spawn_node'))
    if spawn_node:
        cmd += ['--spawn-at-node', spawn_node]
    if not run(cmd, 'level %s' % level_out.name):
        return 1

    if build.get('quilt'):
        _pcfg = (build.get('collision') or {}).get('proxy') or {}
        _logic_units = [v for v in (_pcfg.get('walkable_unit'), _pcfg.get('blocker_unit')) if v]
        _logic_units += ['gameobjects/level_editor/player_spawn_marker',
                         'core/editor_slave/units/skydome/skydome']
        snap_level_to_grid(level_out, build['quilt'], origin,
                           mod_dir / 'build' / 'grid.json',   # cull happened in level_from_glb
                           z_shift=(floor_target is None),
                           logic_units=_logic_units)

    # RUNTIME COLLISION (the `_walkable` quads / `_cbb` boxes).  It runs HERE, after the grid
    # snap, so the map sees the same snap/scale the level records just received.  The output
    # is a Lua mod table, not a bundle resource; the build prints where it went.
    if not build_collision_data(glb, level_res['path'], mod_dir, build, frame,
                                build.get('quilt') or {}, origin):
        return 1

    # -- 4. bundle ------------------------------------------------------------
    out_dir = (mod_dir / 'build' / 'bundles' / name) if args.no_deploy else (deploy_dir / name)
    if not run([sys.executable, HERE / 'mod_bundle_builder.py', bundle_json, '--flat',
                '-o', out_dir], 'bundle %s' % name):
        return 1

    # -- 5. verify ------------------------------------------------------------
    if not run([sys.executable, HERE / 'check_deployed_bundle.py', out_dir, level_res['path']],
               'verify the deployed bundle'):
        return 1

    print('\nDONE.  %s deployed and verified at %s' % (name, out_dir))
    print('       level  %s (%d bytes)' % (level_out.name, level_out.stat().st_size))
    for f in sorted(unit_dir.glob('*.unit')):
        print('       unit   %s (%d bytes)' % (f.name, f.stat().st_size))
    print('       If something looks different from Blender, check the "glb" line above - the'
          ' export step prints every node it wrote.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
