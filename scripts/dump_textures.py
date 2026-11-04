"""dump_textures.py - the .blend's PACKED images, written out for the material pipeline.

    blender --background scene.blend --python dump_textures.py -- <out_dir> <manifest.json>

A .blend packs its images, so the author's 2K maps are inside the file and nothing has to be found on
disk.  This writes, per image used by a material that a PLACED object wears:

    <out_dir>/<image name>.png      the pixels, at their own resolution and channel count
    manifest.json                   name, size, channels, colourspace, packed size, the materials and
                                    the objects that use it, and which slot each material binds it to

The slot a map sits in is what the material writer needs: Gauntlet materials reference textures by
64-bit hash inside named slots (`diffuse_map` and friends), so the manifest records the socket the
image is plugged into (Base Color -> diffuse_map, Normal -> normal_map, ...) rather than the Blender
material's arbitrary node name.
"""
import json
import re
import sys

import bpy

out_dir = sys.argv[sys.argv.index('--') + 1] if '--' in sys.argv else 'textures'
man_path = sys.argv[sys.argv.index('--') + 2] if len(sys.argv) > sys.argv.index('--') + 2 else 'textures.json'

# Blender's socket names -> the material slots Gauntlet uses
SLOTS = {
    'Base Color': 'diffuse_map',
    'Color': 'diffuse_map',
    'Diffuse': 'diffuse_map',
    'Normal': 'normal_map',
    'Roughness': 'roughness_map',
    'Metallic': 'metallic_map',
    'Emission': 'emissive_map',
    'Emission Color': 'emissive_map',
    'Alpha': 'alpha_map',
    'Height': 'height_map',
    'Displacement': 'height_map',
    'Specular': 'specular_map',
}

# ONLY NON-NATIVE GEOMETRY GETS MATERIALS (author, 2026-11-01): the game's own materials are DEV
# HELPERS, dressed into the scene to judge scale and look, and must not be packed or shipped.  The
# decision is the UNIT MAP, not the name: `LIB_` is the master-copy convention and the author's own
# chain is `LIB_Double Chain`, so excluding every LIB_ object dropped the chain's packed metal maps
# (2026-11-03).  A name that resolves to props/ blocks/ gameobjects/ ... is native; a custom unit
# (the chain, the planks, the water) is not, whatever its prefix.
import json as _json
import os as _os
NATIVE_UNITS = ('props/', 'blocks/', 'gameobjects/', 'characters/', 'environments/', 'lights/');
try:
    unit_map = _json.load(open(_os.path.join(_os.path.dirname(out_dir.rstrip('/')), 'unit_map.json')))
except Exception:
    unit_map = {}

def is_native(name: str) -> bool:
    if 'throwaway' in name.lower():
        return True
    base = name[4:] if name.strip().upper().startswith('LIB_') else name
    base = re.sub(r'(?i)_cbb(?=_|$)', '', base)
    unit = unit_map.get(name) or unit_map.get(base)
    return bool(unit) and unit.startswith(NATIVE_UNITS)

users = {}          # image name -> {'materials': set, 'objects': set, 'slots': set}
for mat in bpy.data.materials:
    if mat.node_tree is None:
        continue
    for node in mat.node_tree.nodes:
        if node.type != 'TEX_IMAGE' or node.image is None:
            continue
        img = node.image
        rec = users.setdefault(img.name, {'materials': set(), 'objects': set(), 'slots': set()})
        rec['materials'].add(mat.name)
        # THE NAME SUFFIX WINS.  The author names the maps <set>_basecolor / _normal / _roughness /
        # _height / _ambientOcclusion, and a socket walk is unreliable past an intermediate node (a
        # normal map goes through a Normal Map node, AO through a mix): following one link labelled
        # the normal and the height as diffuse_map.
        low = img.name.lower()
        slot = None
        for suffix, name in (('_basecolor', 'diffuse_map'), ('basecolor', 'diffuse_map'),
                             ('_diff', 'diffuse_map'), ('_albedo', 'diffuse_map'),
                             ('_normal', 'normal_map'), ('normal', 'normal_map'),
                             ('_roughness', 'roughness_map'), ('roughness', 'roughness_map'),
                             ('_metallic', 'metallic_map'), ('_height', 'height_map'),
                             ('_ao', 'ambient_occlusion'), ('ambientocclusion', 'ambient_occlusion'),
                             ('_emissive', 'emissive_map'), ('_specular', 'specular_map')):
            if suffix in low:
                slot = name
                break
        if slot is None:
            slot = 'diffuse_map'
            for link in mat.node_tree.links:
                if link.from_node == node:
                    sock = link.to_socket.name
                    slot = SLOTS.get(sock, sock.lower().replace(' ', '_'))
        rec['slots'].add(slot)

for obj in bpy.data.objects:
    if is_native(obj.name):
        continue
    for slot in getattr(obj, 'material_slots', []):
        if slot.material is None:
            continue
        for node in (slot.material.node_tree.nodes if slot.material.node_tree else []):
            if node.type == 'TEX_IMAGE' and node.image is not None:
                users[node.image.name]['objects'].add(obj.name)

# A MAP NO NON-NATIVE OBJECT WEARS IS A DEV ASSET ONLY.  Every image whose only wearers are `LIB_`
# copies of game assets (the jump plate's own texture, for instance) is dropped here, so nothing the
# game already provides is packed or shipped.
dropped = sorted(k for k, v in users.items() if not v['objects'])
users = {k: v for k, v in users.items() if v['objects']}
if dropped:
    print('TEXTURES skipping %d dev-only map(s): %s' % (len(dropped), ', '.join(dropped)))

manifest = []
for name, rec in sorted(users.items()):
    img = bpy.data.images[name]
    clean = name.replace('.png', '')
    for suffix in ('.001', '.002', '.003', '.004', '.005', '.006', '.007', '.008', '.009'):
        if clean.endswith(suffix):
            clean = clean[:-len(suffix)]
    row = {
        'name': name,
        'clean_name': clean,
        'filepath': img.filepath,
        'packed': img.packed_file is not None,
        'size': list(img.size),
        'channels': img.channels,
        'colorspace': getattr(img.colorspace_settings, 'name', None),
        'slots': sorted(rec['slots']),
        'materials': sorted(rec['materials']),
        'objects': sorted(rec['objects']),
        'output': None,
    }
    if img.size[0] and img.size[1]:
        safe = clean.replace('/', '_').replace('\\', '_')
        if not safe.lower().endswith('.png'):
            safe += '.png'
        path = '%s/%s' % (out_dir.rstrip('/'), safe)
        try:
            img.filepath_raw = path
            img.file_format = 'PNG'
            img.save()
            row['output'] = path
        except Exception as exc:            # never fail the dump over one image
            row['error'] = str(exc)
    manifest.append(row)

with open(man_path, 'w') as fh:
    json.dump(manifest, fh, indent=1)
print('TEXTURES %d image(s), %d written -> %s' % (len(manifest), sum(1 for r in manifest if r['output']), man_path))
for r in manifest:
    print('   %-34s %-9s %sch  slots=%s' % (r['name'][:34], '%dx%d' % tuple(r['size'][:2]),
                                            r['channels'], ','.join(r['slots'])))
