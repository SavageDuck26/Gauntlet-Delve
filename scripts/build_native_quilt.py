#!/usr/bin/env python3
"""Build a quilt piece from a campaign scene whose every object is a GAME ASSET.

    python3 scripts/build_native_quilt.py <spec.json> [--no-deploy]

This is the native-only counterpart to `build_level_mod.py`.  That pipeline assumes the
author supplies meshes: it runs `build_own_units.py` for every kind with a template,
builds materials and textures, and ships them in the bundle.  A scene scraped from a
shipped level has none of that - every object already IS a game unit - so the correct
build is a level of native unit references and ONE resource in the bundle (the level).
Nothing is built, copied, re-materialled or re-collided.

WHAT THE SPEC SAYS (see `scripts/arena_mod/native_quilt/crypt_encounter.json`):

    name, package_path, deploy_dir
    source_blend, work_blend, glb
    level_path       the QUILT name, e.g.
                     modules/d01_crypt/quilts/encounters/crypt_quilt_encounter__xi_ox_xx_xx__01_x
    level_source     the .level file the driver writes (relative to the spec)
    skeleton         a shipped .level of the same family, supplying header/shading metadata
    crop, crop_margin, floor_z, drop, extra_copies   (used by prepare_native_quilt.py)
    cells_ew, cells_ns, cell_units, spawn_at
    unit_map         family -> native resource path; anything left out is auto-resolved
                     from Data/hash_database.json by the family name, and reported.

The pipeline:

    1. prepare_native_quilt.py (Blender) crops/dedupes/shifts the scene -> work_blend
    2. blender_export_glb.py (Blender) -> glb
    3. level_from_glb.py --own-only --own-unit FAMILY=PATH ... -> native .level
    4. snap_level_to_grid(auto_scale: none) puts the piece on its cell corner
    5. mod_bundle_builder.py ships the level alone
    6. check_deployed_bundle.py proves the deployed bytes
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_GAME = Path.home() / '.local/share/Steam/steamapps/common/Gauntlet'
FALLBACK_SKELETON = ROOT / 'assets/exports-samples/samples/level_24abcdf4b1fb4d4a.level'

# A native path can be recovered under more than one prefix (`props/urn_01`,
# `props/d01_common/urn_01`, `units/props/urn_01`).  The shipped catalogue's live paths
# are the d01_* ones, so prefer them; `units/...` is an old alias and `props/<x>` alone
# is the editor tree, not a placed resource.
PREFERRED_PREFIXES = (
    'props/d01_common/',
    'blocks/d01_crypt/',
    'gameobjects/',
    'lights/',
    'decals/',
    'props/d01_crypt/',
    'props/d01_caves/',
    'props/d01_hub_room/',
    'core/',
)

QUILT_RE = re.compile(
    r'^.*?([a-z0-9]+)_quilt_([a-z0-9_]+)__([a-z]+)_([a-z]+)_([a-z]+)_([a-z]+)__([A-Za-z0-9_]+)$')


def base_name(node_name: str) -> str:
    """The pipeline-wide identity rule (level_from_glb.base_name)."""
    name = node_name
    if name[:4].upper() == 'LIB_':
        name = name[4:]
    name = re.sub(r'(?i)_cbb(?=_|$)', '', name)
    while True:
        before = name
        if '#' in name:
            name = name.rsplit('#', 1)[0]
        head, _, tail = name.rpartition('.')
        if tail.isdigit() and head:
            name = head
        if name == before:
            break
    return name


def run(cmd, label: str) -> bool:
    print('\n== %s ==' % label)
    print('   ' + ' '.join(str(c) for c in cmd))
    rc = subprocess.run([str(c) for c in cmd]).returncode
    if rc:
        print('*** %s failed (exit %d)' % (label, rc))
    return rc == 0


def read_glb_json(path: Path) -> dict:
    raw = path.read_bytes()
    if raw[:4] != b'glTF':
        raise SystemExit('%s is not a GLB' % path)
    total = struct.unpack_from('<I', raw, 8)[0]
    off = 12
    while off < total:
        clen, _ctype = struct.unpack_from('<II', raw, off)
        kind = raw[off + 4:off + 8]
        if kind == b'JSON':
            return json.loads(raw[off + 8:off + 8 + clen].decode('utf-8'))
        off += 8 + clen + ((-clen) % 4)
    raise SystemExit('%s has no JSON chunk' % path)


def glb_families(js: dict) -> set[str]:
    return {base_name(n.get('name', '')) for n in js.get('nodes', []) if 'mesh' in n}


def resource_names() -> set[str]:
    """Every recovered resource path we hold, from the two overlays + the catalogue."""
    names: set[str] = set()
    for fname in ('hash_database.json', 'resource_name_overlay.json'):
        path = ROOT / 'Data' / fname
        if not path.is_file():
            continue
        data = json.loads(path.read_text())
        for value in data.values():
            if isinstance(value, str) and '/' in value:
                names.add(value)
    manifest = ROOT / 'Data/bundle_manifest/07_names_by_type.txt'
    if manifest.is_file():
        for line in manifest.read_text(errors='ignore').splitlines():
            fields = line.split()
            if fields and '/' in fields[0]:
                names.add(fields[0])
    return names


def preferred(candidates: list[str]) -> str:
    for prefix in PREFERRED_PREFIXES:
        for path in candidates:
            if path.startswith(prefix):
                return path
    return sorted(candidates, key=lambda p: (len(p), p))[0]


def resolve_unit_map(spec: dict, families: set[str]) -> tuple[dict, list[str]]:
    explicit = {str(k): str(v) for k, v in (spec.get('unit_map') or {}).items()}
    names = resource_names()
    by_last: dict[str, list[str]] = {}
    for path in names:
        if any(path.startswith(p) for p in
               ('textures/', 'materials/', 'lua/', 'audio/', 'animation/',
                'effects/', 'shaders/')):
            continue
        by_last.setdefault(path.rsplit('/', 1)[-1], []).append(path)

    resolved: dict[str, str] = {}
    missing: list[str] = []
    for family in sorted(families):
        if family in explicit:
            resolved[family] = explicit[family]
            continue
        candidates = sorted(set(by_last.get(family, [])))
        if candidates:
            resolved[family] = preferred(candidates)
        else:
            missing.append(family)

    print('\n== native unit map ==')
    for family, path in sorted(resolved.items()):
        tag = 'explicit' if family in explicit else 'resolved'
        print('  %-14s %-40s -> %s' % (tag, family, path))
    for family in missing:
        print('  %-14s %-40s -> NO CANDIDATE (dropped)' % ('UNRESOLVED', family))
    return resolved, missing


def validate_quilt_name(level_path: str) -> bool:
    match = QUILT_RE.match(level_path)
    if not match:
        print('quilt   : *** %r is not <env>_quilt_<shape>__<N>_<E>_<S>_<W>__<variant>'
              % level_path)
        return False
    env, shape, up, right, down, left, variant = match.groups()
    words = {'x': 'wall', 'e': 'through', 'i': 'entrance', 'o': 'exit'}
    sides = 'N %s  E %s  S %s  W %s' % (
        '+'.join(words.get(c, c) for c in up),
        '+'.join(words.get(c, c) for c in right),
        '+'.join(words.get(c, c) for c in down),
        '+'.join(words.get(c, c) for c in left))
    print('quilt   : %s "%s" (%s)  %s' % (env, shape, variant, sides))
    if len(up) != len(down) or len(right) != len(left):
        print('quilt   : *** REFUSING: len(up)==len(down) and len(right)==len(left) is required')
        return False
    return True


def write_mod_json(spec: dict, spec_path: Path, level_out: Path) -> Path:
    """A level-only bundle: one resource, no units, no materials, no textures."""
    mod_path = Path(spec.get('mod_json') or (spec_path.parent / (spec['name'] + '_mod.json')))
    if not mod_path.is_absolute():
        mod_path = (spec_path.parent / mod_path).resolve()
    mod = {
        'name': spec['name'],
        'package_path': spec['package_path'],
        '_comment': ('Native-only quilt piece. Every placement references a game unit; the bundle '
                     'ships the level and nothing else. Built by scripts/build_native_quilt.py.'),
        'resources': [{
            'type': 'level',
            'path': spec['level_path'],
            'source': level_out.name,
        }],
    }
    if spec.get('boot_overlay'):
        mod['boot_overlay'] = spec['boot_overlay']
    mod_path.parent.mkdir(parents=True, exist_ok=True)
    mod_path.write_text(json.dumps(mod, indent=2) + '\n')
    print('\nmod     : wrote %s' % mod_path)
    return mod_path


def record_summary(level_path: Path, unit_map: dict[str, str]) -> None:
    """Read back the bytes the level writer produced and count what is in them."""
    blob = level_path.read_bytes()
    count = struct.unpack_from('<I', blob, 4)[0]
    path_by_hash = {}
    try:
        sys.path.insert(0, str(HERE))
        from bundle_tools import murmur_hash64
        for family, path in unit_map.items():
            path_by_hash[murmur_hash64(path, 0)] = path
    except Exception as exc:
        print('  (kind names unavailable: %s)' % exc)

    kinds: Counter = Counter()
    xs, ys, zs = [], [], []
    for i in range(count):
        base = 128 + i * 72
        unit_hash = struct.unpack_from('<Q', blob, base + 0x20)[0]
        px, py, pz = struct.unpack_from('<fff', blob, base + 0x30)
        xs.append(px)
        ys.append(py)
        zs.append(pz)
        kinds[path_by_hash.get(unit_hash, '0x%016x' % unit_hash)] += 1

    print('\n== level ==')
    print('  file      : %s (%d bytes)' % (level_path, len(blob)))
    print('  records   : %d' % count)
    print('  extent    : x %.2f..%.2f  y %.2f..%.2f  z %.2f..%.2f'
          % (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)) if count else
          '  extent    : empty')
    for path, n in kinds.most_common(40):
        print('  %4d  %s' % (n, path))
    if len(kinds) > 40:
        print('  ... %d more kind(s)' % (len(kinds) - 40))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('spec', type=Path)
    ap.add_argument('--no-deploy', action='store_true',
                    help='build the bundle under <spec dir>/build/bundles instead of the game')
    ap.add_argument('--skip-prep', action='store_true',
                    help='use the existing work_blend (already prepared)')
    ap.add_argument('--skip-export', action='store_true',
                    help='use the existing glb (already exported from work_blend)')
    args = ap.parse_args()

    spec_path = args.spec.expanduser().resolve()
    if not spec_path.is_file():
        raise SystemExit('no such spec: %s' % spec_path)
    spec = json.loads(spec_path.read_text())
    spec_dir = spec_path.parent

    def resolve(value) -> Path:
        p = Path(str(value)).expanduser()
        return p if p.is_absolute() else (spec_dir / p).resolve()

    source = resolve(spec['source_blend'])
    work = resolve(spec['work_blend'])
    glb = resolve(spec['glb'])
    level_out = resolve(spec['level_source'])
    level_out.parent.mkdir(parents=True, exist_ok=True)
    skeleton = resolve(spec['skeleton']) if spec.get('skeleton') else FALLBACK_SKELETON
    if not skeleton.is_file():
        print('skeleton: %s is missing; falling back to %s' % (skeleton, FALLBACK_SKELETON))
        skeleton = FALLBACK_SKELETON
    blender = str(spec.get('blender') or 'blender')

    print('native  : %s' % spec['name'])
    print('source  : %s' % source)
    print('work    : %s' % work)
    print('glb     : %s' % glb)
    print('level   : %s -> %s' % (level_out, spec['level_path']))
    print('skeleton: %s' % skeleton)
    if not validate_quilt_name(spec['level_path']):
        return 1

    if not args.skip_prep:
        if not run([blender, '-b', source, '-P', HERE / 'prepare_native_quilt.py', '--', spec_path],
                   'prepare the native scene'):
            return 1
    if not args.skip_export:
        if not run([blender, '-b', work, '-P', HERE / 'blender_export_glb.py', '--', glb],
                   'export the prepared scene'):
            return 1
    if not glb.is_file():
        raise SystemExit('no GLB at %s' % glb)

    js = read_glb_json(glb)
    families = glb_families(js)
    print('\nscene   : %d mesh node(s), %d distinct kind(s)' % (
        sum(1 for n in js.get('nodes', []) if 'mesh' in n), len(families)))

    resolved, missing = resolve_unit_map(spec, families)
    map_out = resolve(spec.get('unit_map_out') or 'unit_map_resolved.json')
    map_out.parent.mkdir(parents=True, exist_ok=True)
    map_out.write_text(json.dumps({
        '_comment': 'family -> game-native unit path, as resolved by build_native_quilt.py',
        'units': resolved,
        'unresolved': missing,
    }, indent=2, sort_keys=True) + '\n')
    print('map     : %s' % map_out)
    if not resolved:
        print('*** nothing resolved - refusing')
        return 1

    # A QUILT PIECE IS A DIFFERENT LEVEL BODY (FINDINGS 9H.57).  `--scratch` builds a hub
    # skeleton with no OBJECT SET table; the dungeon's LevelResource.object_set_names then
    # resolves a NULL level and reads +0x5c (crash 0xC0000005 at 0x42DE64).  The donor-body
    # path preserves the shipped quilt encounter's object-set table, shading and section
    # layout and replaces only the entity slots.  `scratch: false` selects it.
    scratch = bool(spec.get('scratch', True))
    cmd = [sys.executable, HERE / 'level_from_glb.py', glb, skeleton, level_out,
           '--own-only', '--mesh-frame', 'engine']
    if scratch:
        cmd.append('--scratch')
    for family, path in sorted(resolved.items()):
        cmd += ['--own-unit', '%s=%s' % (family, path)]
    if scratch and spec.get('spawn_at'):
        cmd += ['--spawn-at', str(spec['spawn_at'])]
    if scratch and spec.get('shading'):
        # `--scratch` uses the fixed sample skeleton for its non-entity sections, so the
        # metadata it would otherwise write is core/rendering/default_outdoor.  A crypt
        # piece wants the donor encounter's own shading environment; this is read out of
        # that level's 4-entry metadata list, not guessed.
        cmd += ['--shading', str(spec['shading'])]
    if scratch and spec.get('no_skydome'):
        cmd.append('--no-skydome')
    if not scratch:
        # The donor body's logic slots are not protected when `keep_from` is an empty level;
        # this lets our native keydoor/jump pads/key/spawn marker take slots.  Without it the
        # writer leaves generator-managed units out.
        if spec.get('allow_logic', True):
            cmd.append('--allow-logic')
        if spec.get('keep_from'):
            cmd += ['--keep-from', str(resolve(spec['keep_from']))]
    if not run(cmd, 'write the native level'):
        return 1

    # The cell snap.  A quilt piece is placed by its cells, so the content must start at
    # (0, 0).  `auto_scale: none` does NOT rescale: the native meshes are the game's own
    # size and stretching them would be visible on every wall.
    sys.path.insert(0, str(HERE))
    from build_level_mod import snap_level_to_grid
    quilt = {
        'cells_ew': int(spec.get('cells_ew', 2)),
        'cells_ns': int(spec.get('cells_ns', 2)),
        'cell_units': int(spec.get('cell_units', 16)),
        'auto_scale': str(spec.get('auto_scale', 'fill')),
    }
    if scratch:
        snap_level_to_grid(level_out, quilt, origin=None,
                           grid_out=spec_dir / 'build' / 'grid.json', z_shift=False)
    else:
        # Donor-body levels already carry the shipped piece's coordinates; the writer hides
        # the donor's unused slots 100 km up, so a cell snap would drag our units there.
        print('grid    : donor mode - placements keep their authored coordinates; no cell snap')

    mod_path = write_mod_json(spec, spec_path, level_out)
    deploy_dir = Path(spec.get('deploy_dir') or (DEFAULT_GAME / 'mods/bundles')).expanduser()
    out_dir = ((spec_dir / 'build' / 'bundles' / spec['name']) if args.no_deploy
               else (deploy_dir / spec['name']))
    if not run([sys.executable, HERE / 'mod_bundle_builder.py', mod_path, '--flat', '-o', out_dir],
               'bundle %s' % spec['name']):
        return 1
    if not run([sys.executable, HERE / 'check_deployed_bundle.py', out_dir, spec['level_path']],
               'verify the deployed bundle'):
        return 1

    record_summary(level_out, resolved)
    print('\nDONE. %s -> %s' % (spec['name'], out_dir))
    print('      register %s in a layout\'s encounters table to place it (QuiltExtras).'
          % spec['level_path'].rsplit('/', 1)[-1])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
