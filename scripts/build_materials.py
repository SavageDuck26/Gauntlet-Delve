#!/usr/bin/env python3
"""build_materials.py - turn the .blend's packed maps into game-readable textures and a material.

    python3 scripts/build_materials.py scripts/arena_mod/quilt_test_mod.json

Inputs are what `dump_textures.py` wrote: the packed images as PNG plus `textures.json`, which records
each map's slot (from the author's <set>_basecolor / _normal naming).

DIFFUSE AND NORMAL ONLY.  Measured over the corpus (1,657 materials, 6,623 slot references, 245 named
textures): `diffuse_map` is 19.5% of every slot reference, `normal_map` is next, the only other named
slots are `specular` and `glossiness`, and NO shipped texture is a packed/ORM map.  So a piece needs
those two, and `height` is dropped always - not painted here, not used by the game.

TEXTURES.  A `.texture` resource IS a raw DDS file.  Diffuse -> DXT1, normal -> ATI2/BC5, encoded by the
pure-numpy encoders in resource_tools/texture_tools.py.

MATERIAL.  Cloned from a NATIVE .material so shader, passes, scalars and trailing parameters are the
game's own - a hand-written 52-byte material crashes world-object shaders.  The clone is a BYTE COPY with
the two 64-bit texture hashes patched in place, never a decode/re-encode: material_tools round-trips only
303 of 1,644 shipped materials byte-exactly, so re-encoding would quietly change parameters.  A hash is
patched only where it occurs exactly once and 8-byte aligned, and the result is re-read to verify.
"""
import argparse
import json
import pathlib
import struct
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from bundle_tools import murmur_hash64                      # noqa: E402
from resource_tools import texture_tools                    # noqa: E402

DIFFUSE_THIN = 0x3aa8b87e
NORMAL_THIN = 0xf5c97d31
FORMAT = {'diffuse_map': 'dxt1', 'normal_map': 'ati2'}


def find_entry_value(blob, thin, tex_count):
    """The texture hash bound to `thin`, read from the 16-byte entries after the header."""
    for i in range(min(tex_count, 64)):
        off = 24 + i * 16
        if off + 16 > len(blob):
            break
        _idx, thin_i, tex = struct.unpack_from('<IIQ', blob, off)
        if thin_i == thin:
            return tex, off + 8
    return None, None


def patch_unique(blob, old, new, where):
    """Replace the 8-byte little-endian `old` at `where`, after proving it is unique and aligned."""
    pat = struct.pack('<Q', old)
    hits, start = [], 0
    while True:
        i = blob.find(pat, start)
        if i < 0:
            break
        hits.append(i)
        start = i + 1
    if hits != [where]:
        raise SystemExit('material: expected 0x%016x exactly once at 0x%x, found %s'
                         % (old, where, [hex(h) for h in hits]))
    if where % 8:
        raise SystemExit('material: texture hash at 0x%x is not 8-byte aligned' % where)
    blob[where:where + 8] = struct.pack('<Q', new)


def patch_all(blob, old, new):
    """Replace EVERY 8-byte little-endian `old` with `new`; return the offsets changed.

    A MATERIAL SET is not a single material: `blocks/d01_caves/caverock_set` carries 32 swatch
    entries (caverock_floor_01, caverock_wall, caverock_stalagmites_01, ...) and the unit's mesh
    string selects ONE of them.  find_entry_value() only ever returns the FIRST entry whose thin
    hash matches, which for that set is the STALAGMITES swatch - remapping it would texture the
    wrong surface.  Naming the texture hash the chosen swatch already binds
    (build.material_swatch) targets the right one without having to model the set's
    variable-length record layout: an 8-byte texture hash is unambiguous wherever it appears, so
    every occurrence is rewritten.
    """
    pat = struct.pack('<Q', old)
    hits, start = [], 0
    while True:
        i = blob.find(pat, start)
        if i < 0:
            break
        hits.append(i)
        start = i + 1
    for i in hits:
        blob[i:i + 8] = struct.pack('<Q', new)
    return hits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('mod_json', type=pathlib.Path)
    a = ap.parse_args()
    spec = json.loads(a.mod_json.read_text())
    build = spec.get('build') or {}
    mod_dir = a.mod_json.resolve().parent
    bdir = mod_dir / 'build'

    man_path = bdir / 'textures.json'
    if not man_path.exists():
        print('no %s - run dump_textures.py first' % man_path)
        return 1
    maps = json.loads(man_path.read_text())

    default_clone = build.get('material_clone') or \
        'scripts/Exports/extracted_materials/raw/b5fc7d0ebe08efc9.material'
    # A MATERIAL PER TEXTURE SET can need a DIFFERENT NATIVE CLONE.  The chain's custom metal map
    # must ride the game's chain shader (`props/d01_crypt/chains_var01`), not the wood clone; the
    # wood set keeps the existing source.  Keys are the lowercase map stem (`medieval_metal_1`).
    clones = build.get('material_clones') or {}
    names = build.get('material_names') or {}
    no_remap_by_set = build.get('material_no_remap_by_set') or {}

    # one material per texture SET: a set is the shared stem of its maps
    sets = {}
    for row in maps:
        slot = (row.get('slots') or [None])[0]
        if slot not in FORMAT:              # diffuse + normal only; height is never used
            continue
        stem = row['clean_name']
        for suffix in ('_basecolor', '_normal', '_diff', '_norm'):
            if stem.endswith(suffix):
                stem = stem[:-len(suffix)]
                break
        sets.setdefault(stem.lower(), {})[slot] = row

    out_dir = bdir / 'materials'
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    for stem, slots in sorted(sets.items()):
        clone_rel = clones.get(stem) or default_clone
        clone_src = pathlib.Path(clone_rel)
        if not clone_src.is_absolute():
            clone_src = (HERE.parent / clone_rel).resolve()
        if not clone_src.exists():
            print('  %-24s clone source missing: %s' % (stem, clone_src))
            continue
        blob = bytearray(clone_src.read_bytes())
        tex_count = struct.unpack_from('<I', blob, 4)[0]
        shader = struct.unpack_from('<Q', blob, 8)[0]
        print('material : cloning %s (%d bytes, tex_count %d, shader 0x%016x)'
              % (clone_src.name, len(blob), tex_count, shader))
        if 'diffuse_map' not in slots:
            print('  %-24s skipped: no basecolor map' % stem)
            continue
        paths = {}
        for slot, row in sorted(slots.items()):
            tail = 'diff' if slot == 'diffuse_map' else 'norm'
            tex_path = 'custom/duckomp_room/%s_%s' % (stem, tail)
            # (texture paths stay descriptive; the MATERIAL name is what the trailer names)
            dds = bdir / 'textures' / (tex_path.rsplit('/', 1)[-1] + '.dds')
            texture_tools.png_to_dds(row['output'], str(dds), fmt=FORMAT[slot])
            paths[slot] = (tex_path, murmur_hash64(tex_path), dds)
        print('  %-24s %s' % (stem, ', '.join('%s -> %s' % (s, p[0]) for s, p in sorted(paths.items()))))

        mat = bytearray(blob)
        ok = True
        patched = {}
        # CONTROL (FINDINGS 9H.84): build.material_no_remap ships the template's material
        # UNMODIFIED.  Per-set override is needed when one set rides a native clone whose maps must
        # be replaced (the chain) while another set is already authored in its source (the wood).
        no_remap = bool(no_remap_by_set.get(stem, build.get('material_no_remap')))
        # WHICH SWATCH TO REPAINT.  A material SET carries one diffuse+normal pair per swatch and
        # the unit's mesh string selects one of them; find_entry_value() returns only the FIRST
        # thin-hash match, which in caverock_set is the stalagmites swatch.  build.material_swatch
        # names the texture hash the wanted swatch already binds, and patch_all() rewrites every
        # occurrence of that hash - no model of the set's record layout needed.
        swatch = build.get('material_swatch') or {}
        for slot, (tex_path, new_hash, _dds) in sorted(paths.items()):
            if no_remap:
                print('      %-12s left on the template material (no-remap control)' % slot)
                patched[slot] = (tex_path, new_hash, _dds)
                continue
            if slot in swatch:
                old_hash = int(str(swatch[slot]), 16)
                hits = patch_all(mat, old_hash, new_hash)
                if not hits:
                    print('      %-12s swatch 0x%016x not present in the clone - skipped'
                          % (slot, old_hash))
                    ok = False
                    break
                patched[slot] = (tex_path, new_hash, _dds)
                print('      %-12s 0x%016x -> 0x%016x  %s  @%s'
                      % (slot, old_hash, new_hash, tex_path,
                         ','.join(hex(h) for h in hits)))
                continue
            thin = DIFFUSE_THIN if slot == 'diffuse_map' else NORMAL_THIN
            old_hash, where = find_entry_value(mat, thin, tex_count)
            if old_hash is None:
                # A NATIVE CLONE NEED NOT CARRY BOTH SLOTS.  `props/d01_crypt/chains_var01` is a
                # diffuse-only chain material; skip the absent normal instead of refusing the
                # whole material.  The diffuse patch is still what makes the custom texture show.
                print('      %-12s the clone has no %s entry - skipped' % (stem, slot))
                continue
            patch_unique(mat, old_hash, new_hash, where)
            patched[slot] = (tex_path, new_hash, _dds)
            print('      %-12s 0x%016x -> 0x%016x  %s  @0x%x'
                  % (slot, old_hash, new_hash, tex_path, where))
        if not ok or 'diffuse_map' not in patched:
            print('  %-24s skipped: no usable diffuse patch' % stem)
            continue

        out = out_dir / ('%s_mat.material' % stem)
        out.write_bytes(bytes(mat))
        again = out.read_bytes()
        changed = sum(1 for i in range(len(again)) if again[i] != blob[i])
        # VERIFY BY PRESENCE, not by position.  In swatch mode the patched entry is not the first
        # thin-hash match, so find_entry_value() would read the WRONG slot and report a false
        # failure; the texture hash itself is the unambiguous proof that the repaint landed.
        verified = True if no_remap else all(
            struct.pack('<Q', h) in again for _s, (_p, h, _d) in patched.items())
        print('      wrote %s (%d bytes)  changed bytes %d  hashes verified %s'
              % (out.name, len(again), changed, verified))
        mat_path = (names.get(stem) or build.get('material_name')
                    or ('custom/duckomp_room/%s_mat' % stem))
        made.append({'material': mat_path,
                     'material_hash': '0x%016x' % murmur_hash64(mat_path),
                     'file': str(out),
                     'clone_from': str(clone_src),
                     'shader': '0x%016x' % shader,
                     'textures': {s: {'path': p, 'hash': '0x%016x' % h, 'dds': str(d)}
                                  for s, (p, h, d) in patched.items()}})

    (bdir / 'materials.json').write_text(json.dumps(made, indent=1))
    print('materials: %d written -> %s' % (len(made), bdir / 'materials.json'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
