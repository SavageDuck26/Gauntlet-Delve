"""dump_scene.py - the .blend as the source of truth for PLACEMENTS (run inside Blender).

    blender --background scene.blend --python dump_scene.py -- <out.json>

An exported GLB is a lossy view of the scene: modifiers are applied or dropped, geometry-nodes
instances may be realised or not, mirror modifiers either bake into unique meshes or vanish, and a
hand export loses every tag.  The .blend holds all of it, so this writes what a level actually needs:

    objects[]   name, data name, world matrix (row-major 16), the object's own scale, its MIRROR
                modifiers (axis mask + the mirror object's frame matrix), and the INSTANCES the
                depsgraph reports for it (each with its own world matrix);
    meta        the scene's frame, so the caller can convert.

Nothing is decided here - which end of an instance pair is content, and how a mirror expands, is the
builder's business (it has the LIB_ naming rule and the cell box).  This is only the raw scene.
"""
import json
import sys

import bpy

out = sys.argv[sys.argv.index('--') + 1] if '--' in sys.argv else 'scene.json'

dg = bpy.context.evaluated_depsgraph_get()

# instances, grouped by the object they instance
instances = {}
coll_only = 0
for inst in dg.object_instances:
    if not inst.is_instance:
        continue
    src = getattr(inst, 'instance_object', None)
    if src is None:
        coll_only += 1
        continue
    instances.setdefault(src.name, []).append([list(row) for row in inst.matrix_world])

rows = []
for o in bpy.data.objects:
    if o.type not in ('MESH', 'CURVE', 'SURFACE', 'FONT', 'META'):
        continue
    mirrors = []
    for m in o.modifiers:
        if m.type != 'MIRROR':
            continue
        frame = None
        if m.mirror_object is not None:
            frame = [list(row) for row in m.mirror_object.matrix_world]
        mirrors.append({'axes': [bool(a) for a in m.use_axis], 'frame': frame})
    rows.append({
        'name': o.name,
        'data': o.data.name if o.data is not None else None,
        'matrix': [list(row) for row in o.matrix_world],
        'scale': list(o.scale),
        'mirrors': mirrors,
        'instances': instances.get(o.name, []),
        'hidden': bool(o.hide_render),
        'verts': len(o.data.vertices) if o.type == 'MESH' and o.data is not None else None,
    })

doc = {
    'blender': bpy.app.version_string,
    'objects': rows,
    'collection_instances': coll_only,
}
with open(out, 'w') as fh:
    json.dump(doc, fh)
print('SCENE %d object(s), %d with instances, %d collection instance(s) -> %s'
      % (len(rows), sum(1 for r in rows if r['instances']), coll_only, out))
