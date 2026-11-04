# Camera nodes in a level — the format, the runtime contract, and the per-quilt authoring route

**Status:** decoded from the shipped levels + the Lua source, implemented in the build, and deployed
in the quilt test level.  The level bytes and the unit-data section are verified; the in-game camera
feel is the author's to judge.  The research log entry is **FINDINGS 9H.143**; the implementation
commit is **`d733411`**.

This document is the practical companion to 9H.143.  It answers three questions:

1. what the engine calls a camera node,
2. how it is stored in a `.level`, and
3. how this pipeline turns the author's `NAV_camera_node` into one — and how to rebuild it safely.

---

## 1. What a camera node is (and is not)

A camera node is **not** a camera unit.  It is the game's own

```
gameobjects/room_marker/room_marker
```

unit with **per-instance unit data** `camera_marker = true`.

The marker's mesh is a **corner-anchored 0..1 cube** (measured from
`gameobjects/room_marker/room_marker.unit`: one mesh, 24 vertices, `min (0,0,0)`,
`max (1,1,1)`).  Therefore:

| record field | meaning for a camera marker |
| --- | --- |
| `position` | the volume's **min corner** |
| `scale` | the volume's **size** (x, y, z) |
| `rotation` | the volume's orientation (identity in our build; a 0..1 cube stays a box under 90° rotations) |
| unit data | `camera_marker = 1` and `id = <name>` |

The engine's camera-node graph is an AABB graph, not a spline: a marker is a **volume**.

### Runtime contract (`game-source/.../lua/managers/`)

* `DungeonManager.check_for_room_markers(level)` (`dungeon_manager.lua:141`) scans the level for
  `room_marker` units and reads `Unit.get_data(unit, "camera_marker")`.  Every truthy value creates a
  `DungeonNode` of type `camera_marker` (`dungeon_node.lua:351`) and appends it to
  `DungeonManager.camera_nodes`.
* **Quilt blocks are safe.**  In `register_dungeon` (`dungeon_manager.lua:252`) a quilt block calls
  `check_for_room_markers` but **ignores** the "found markers" result, so the block's own node is
  still created.  Only a **room** level (`:223`) suppresses its room node when it contains a marker.
  Put camera markers in **quilt pieces**, not in room levels.
* `CameraManager:set_camera_nodes(camera_nodes)` (`camera_manager.lua:629`) builds
  `CameraNodeGraph` from the markers' world AABBs.
* `DungeonManager:get_camera_node_at(position, heed_z)` (`dungeon_manager.lua:355`) chooses the
  closest camera marker; `DungeonNode.distance_to` (`dungeon_node.lua:70`) is an AABB distance that
  **includes z**.  A marker that does not contain the party's z is never selected.
* `CameraManager.smooth_follow` / `clamp_to_room` (`camera_manager.lua:535`) use the selected node's
  `world_bounds`; `set_node_camera_values` (`:405`) derives the follow distance from the node's
  x/y area (unless `camera_distance_override` is set).

### How common is it in shipped data?

Across **671 shipped `.level` files** there are **1,487 `room_marker` units** and **zero with
`camera_marker = true`**.  The path is live in code but unused by the shipped corpus; normal camera
containment in the campaign comes from the room/quilt node graph.  That is why registering a marker
does not collide with a shipped convention — and why the marker must be authored deliberately.

## 2. Where the flag is stored — the unit-data section

A `.level` is the header, a **72-byte unit record table**, a 24-byte epilogue, then the
**per-unit pointer table** and the **property lists**, then the metadata section and the rest
(see `LEVEL_RECORD_LAYOUT.md` for the record table itself).

```
offset
0x80 + 72*n     24-byte epilogue (1,1,1,1,0,0,0,0)
            n × u32   ABSOLUTE file offsets, one per unit (0 = no data)
                      ... variable-length property lists ...
  u32[14]             metadata section starts here
```

The pointer table's base is `u32[3]` in the header (the same section the engine's per-unit pass
walks).  The data area is therefore `[u32[3] + 4*n, u32[14])`.  Measured against
`room_caves_floor_adventure_3.level`: n=417, pointer table at `30176`, first list at
`30176 + 4*417 = 31844`, metadata at `35712` — 96 units carry data.

### A property list

```
u32 property_count
repeat property_count times:
    u32 array_count
    u32 key            // HIGH 32 BITS of MurmurHash64A(name)
    u32 type           // 1 = uint32 (bool), 2 = float32, 3 = string
    values             // type 1/2: 4 bytes each
                       // type 3 : u32 length INCLUDING the null, then bytes padded to 4
```

Strings are padded to 4 bytes **including** the null: `"entrance"` is length 9 and occupies 12
bytes; `"NAV_camera_node"` is length 15, so 16 bytes with the null.

Known keys (high 32 bits of MurmurHash64A, seed 0):

| data name | key | type | used by |
| --- | --- | --- | --- |
| `camera_marker` | `0xe6980d80` | 1 (uint/bool) | this camera node |
| `encounter_marker` | `0xe53ff03f` | 1 | encounter nodes |
| `id` | `0xb0d09cc7` | 3 (string) | node name (`DungeonNode.name`, `debug_name`) |
| `camera_distance_override` | (float property) | 2 | shipped markers that override the follow distance |

A camera marker's list is exactly:

```
property_count = 2
  camera_marker : type 1, value 1
  id            : type 3, value "NAV_camera_node\0"
```

## 3. Why the author's `NAV_camera_node` is an **anchor**, not a volume

In `quilt_test.blend`:

| property | value |
| --- | --- |
| type | mesh cube |
| location (Blender x, north, up) | `(28.1626, 8.2332, 12.8073)` |
| dimensions | `0.830 × 0.873 × 0.873 m` |
| walkable floor (`NAV_Planks_walkable` top) | `up 5.51` |
| walkable footprint | `x 0.31..56.02`, north `-10.76..-5.36` |

The node sits **≈7.3 m above the player** and is sub-metre wide.  As a camera **volume** it can
never contain the party, so `distance_to` would never choose it — registering it verbatim would
be inert.

The chosen behaviour is **the active per-quilt camera**: the node's **x/z is the volume's centre**
and the **volume comes from the quilt's walkable footprint**.  Concretely, `level_from_glb`
computes, in the GLB (Y-up) frame:

```
cx, cz        = the camera node's world-AABB centre in x / north
walk_lo/hi    = union AABB of every *_walkable* mesh in the scene
margin        = 1.0
rx            = max(cx - walk_lo.x, walk_hi.x - cx, 4.0) + margin
rz            = max(cz - walk_lo.north, walk_hi.north - cz, 4.0) + margin
up_lo         = walk_lo.up - 2.0
up_hi         = max(walk_hi.up, camera_node.max_up) + 1.0
volume        = [cx-rx .. cx+rx, up_lo .. up_hi, cz-rz .. cz+rz]
```

then converts the box to the engine frame and writes a native `room_marker` with
`position = min`, `scale = size`, `rotation = identity`, `material = 0`.

The resulting deployed volume in the current build (`fill_x` 1.1429, after the quilt snap):

| axis | range |
| --- | --- |
| x (east-west) | `-0.79 .. 65.16` |
| y (north) | `3.23 .. 13.23` |
| z (up) | `-2.01 .. 12.21` |

The walk surface after the snap is `up 0 .. 3.48`, so the party is inside the volume and the marker
is selected while it is on the piece.

The 1-unit x/z margin deliberately lets the party at the very edge stay inside; it can make the
invisible volume reach slightly past the 64×16 cell (here x starts at -0.79).  That is harmless (the
marker has no mesh) and the grid's visual-bounds report ignores it because the unit **carries data**
— a data-carrying unit is logic, not visible content.

## 4. The pipeline

### 4.1 `blender_camera_map.py` (Blender probe)

```
blender --background <scene.blend> --python scripts/blender_camera_map.py -- build/camera.json
```

Runs inside Blender and writes:

```json
{
  "nodes": [
    {"name": "NAV_camera_node",
     "min": [27.747566, 12.370876, -8.669582],
     "max": [28.577621, 13.243649, -7.796811]}
  ],
  "walkable": {
    "min": [0.309372, 2.025991, -10.760357],
    "max": [56.015816, 5.510293, -5.364714]
  }
}
```

* Coordinates are in the **GLB (Y-up) frame**: Blender `(x, y, z) -> (x, z, -y)`.
* `nodes` are every object whose name contains `camera` and starts with `NAV_`; a mesh is measured by
  its evaluated world AABB, an Empty gets a half-metre box.
* `walkable` is the union of every `*_walkable*` mesh's world AABB (modifiers included).
* `--` is required; the argument after it is the output path.

### 4.2 `level_from_glb.py --camera-map`

* Reads the probe JSON (it takes precedence over any `NAV_camera*` node in the GLB).
* Builds the volume as in §3, converts to the engine frame, appends it to the placement list **after**
  the cull/cap (a camera is logic and must never be dropped because the body was tight), and writes
  the record with the engine-frame AABB.
* `record()` attaches `_unit_data = encode_unit_properties([...])`; `write_scratch_level` emits the
  pointer table and the property lists; the header offsets past the data shift accordingly.
* `snap_level_to_grid` validates every nonzero pointer (inside the data area, list parses before
  `u32[14]`) instead of requiring the table to be zero.  That old guard is what rejected the first
  camera build with “the pointer table is not zero”.
* `blender_nav_map.py` skips `NAV_camera*`; the active `collision_map.py` ignores any name without
  `_walkable` / `_cbb`, so the camera never becomes a collision proxy in either route.

### 4.3 Config (local, gitignored)

The build config needs a `camera` block so `build_level_mod.py` runs the probe and passes the map:

```json
"camera": {
  "_comment": "NAV_camera_node -> native room_marker with camera_marker=true; blender_camera_map.py reads the anchor + walkable AABB from the .blend."
}
```

The generated map is `scripts/arena_mod/build/camera.json`.

If the probe finds no `NAV_camera*` (a scene save dropped the node), the build keeps the **previous**
`camera.json` and prints `keeping the last N anchor(s)` instead of silently deleting the marker.
Delete `build/camera.json` (or remove the `camera` block) to drop the camera from the level.

## 5. Building it

### 5.1 The safe command (the one used for the deployed build)

The `.blend` is newer than the working visual GLB, but the **only** blend change is the camera node;
the camera probe covers it.  Do **not** re-export the whole scene just for the camera: a full
`blender_export_glb.py` run measured **362 shared nodes with changed translation/mesh** (the realised
instance numbering shifts), which would rebuild the level on different unit keys.

Build from an explicit copy of the exact working GLB (same bytes, fresh mtime so the stale-GLB guard
is satisfied honestly rather than silently bypassed):

```bash
cd "$HOME/Documents/Coding/GauntletModLoader/model_tests/LevelFiles"
cp Levels/quilt_test.glb Levels/quilt_test.camera-base.glb

cd "$HOME/Documents/Coding/Gauntlet-Reverse-Engineering"
python3 scripts/build_level_mod.py scripts/arena_mod/quilt_test_mod.json \
  --glb "$HOME/Documents/Coding/GauntletModLoader/model_tests/LevelFiles/Levels/quilt_test.camera-base.glb"
```

The build does the camera probe, the collision/unit/level stages, the `fill_x` snap (including the
camera record), the bundle and `check_deployed_bundle.py`.

This is the **camera-only** route.  When the visual scene itself changes (the 2026-11-04 04:19 blend
added the `caverock_wall_low_2c.001` wall instances and `NAV_Water Blocker_cbb`), re-export normally:
the build then reads the new GLB and the camera probe still supplies the anchor (or preserves the
last one — see §4.3).  The 05:47 final build did exactly that from the 05:46 blend: the low wall is now
two Array objects (`caverock_wall_low_2c.001` east and `.002` west), both tagged native; the outer
low wall is excluded from the auto-scale (`quilt.scale_ignore`), its west instances are kept
(`quilt.keep_outside`), and the GLB offset / rotation-scale fixes are disabled because the blend
owns the mirror (9H.148 supersedes 9H.146/9H.147).  The 05:33 blend also fixed `LEVEL_MIDPOINT`,
which the NAV rail/water mirror modifiers use, so their collision proxies now mirror correctly
(9H.149).  The camera marker was kept.

### 5.2 When to use `--export` instead

Use `--export` only when the **visual scene** actually changed (meshes, instances, materials).  It
re-exports the blend, and the realised-instance naming/order can move; the level is rebuilt from the
new GLB.  The camera probe is independent and keeps working either way.

### 5.3 Regenerating the visual base copy

After an intentional export, refresh the base copy:

```bash
cp Levels/quilt_test.glb Levels/quilt_test.camera-base.glb
```

## 6. Verifying a build

The camera marker is the `room_marker` record with a **nonzero data pointer**.  A compact check:

```python
import struct, sys
sys.path.insert(0, 'scripts')
from resource_tools.level_tools import decode_level

blob = open('scripts/arena_mod/custom_duckomp_room.level', 'rb').read()
d = decode_level(blob)
n = d['entity_count']
ptr = struct.unpack_from('<I', blob, 12)[0]     # u32[3], the pointer table
ROOM = 0xab30e1901b77b73e                       # gameobjects/room_marker/room_marker

for i, e in enumerate(d['entities']):
    if int(e['template_hash'], 16) != ROOM:
        continue
    off = struct.unpack_from('<I', blob, ptr + 4*i)[0]
    print(i, 'pos', e['position'], 'scale', e['scale'], 'data ptr', off)
    cnt = struct.unpack_from('<I', blob, off)[0]; q = off + 4
    for _ in range(cnt):
        ac, key, typ = struct.unpack_from('<III', blob, q); q += 12
        if typ == 1:
            vals = [struct.unpack_from('<I', blob, q + 4*k)[0] for k in range(ac)]; q += 4*ac
        elif typ == 2:
            vals = [struct.unpack_from('<f', blob, q + 4*k)[0] for k in range(ac)]; q += 4*ac
        else:
            vals = []
            for k in range(ac):
                ln = struct.unpack_from('<I', blob, q)[0]; q += 4
                vals.append(blob[q:q+ln]); q += (ln + 3) & ~3
        print('   key 0x%08x type %d values %r' % (key, typ, vals))
```

For the 05:47 final deployed build (from the 05:46 blend) this prints:

```
526 pos [-0.789, 3.2331955, -2.0049326] scale [65.95, 9.999997, 14.217658] data ptr 40356
   key 0xe6980d80 type 1 values [1]
   key 0xb0d09cc7 type 3 values [b'NAV_camera_node\x00']
```

Current deployed numbers (2026-11-04 05:47, `fill_x` 1.1429):

| item | value |
| --- | --- |
| level records | **529** (527 placements + spawn/sky) |
| level bytes | **45,120** |
| level md5 | `60f3d980accd2cad475f23e90eca6c37` |
| unit-data pointers | **1** (the camera) |
| data area | pointer table `38240`, data `40356..40408`, metadata `40408` |
| bundle | 8,082,379 B, md5 `15fb7fdfea29e16e236eed4c0eeba3e9`, 64 resources |
| verification | `check_deployed_bundle.py` **OK** |

## 7. Authoring more camera nodes / tuning the volume

* **One marker per quilt** is the intended shape.  The probe picks up every `NAV_camera*` object and
  emits one marker per object; each volume is centred on its own anchor and uses the **same** union
  walkable AABB.  Two markers on one piece produce overlapping volumes; both would contain the party
  and the selection is then ambiguous.  Prefer one marker per piece, or split the piece's walkable
  claims so the volumes do not overlap.
* **Move/resize the anchor** in Blender to move the volume: the volume is symmetric around the
  node's x/z and its top is the node's top + 1.  The node's **x/z** is what matters for placement;
  its **height** controls the volume top (the bottom is the walk surface - 2).
* **The margin and z slack are hardcoded** in `level_from_glb.py` (`margin = 1.0`,
  `up_lo = walk_lo.up - 2.0`, `up_hi = max(walk_hi.up, camera.max_up) + 1.0`).  Change them there if a
  piece needs a different footprint.
* **The marker volume may reach past the cell** (the 1-unit margin).  That is intentional and
  invisible; the grid's visual-bounds report skips data-carrying units, so it no longer warns.
* **To make the camera hard-clamp**, give the marker a graph neighbour: `CameraNodeGraph` links
  markers whose AABBs touch within their radii.  A single marker has no neighbours, so
  `clamp_to_room` sets the bounds to ±inf and the camera simply follows the party; that is the
  behaviour of this build.  A second marker (or a different camera design) is the route to clamping.

---

## 8. Troubleshooting

| symptom | check |
| --- | --- |
| the marker is in the level but the camera never changes | the volume must contain the party **including z**; print the marker AABB and compare with the spawn/walk-surface z.  A marker above the floor is inert. |
| a scene save removed `NAV_camera_node` | the probe finds 0 anchors and the build keeps the last `build/camera.json` (it logs `keeping the last N anchor(s)`).  Delete that file, or remove the `camera` config block, to drop the marker. |
| `grid : REFUSING - ... unit-data pointer(s) do not resolve` | the pointer table entry must be an absolute offset in `[table_end, u32[14])` and its list must parse; the validator in `snap_level_to_grid` prints the first bad entries. |
| the build refuses `the .blend is NEWER than the GLB` | use the `--glb <copy>` route in §5.1, or `--export` if the visual scene really changed. |
| the level rebuilds with different units / pieces moved | a full `--export` renumbered the realised instances; go back to the working GLB copy and the camera probe. |
| the camera marker becomes a wall | the legacy `blender_nav_map.py` is supposed to skip `NAV_camera*`; the active `collision_map.py` only consumes `_walkable`/`_cbb`, so a collision shape would mean the object was renamed. |
| the camera does not clamp at the piece edge | expected with a single marker (no neighbours): `clamp_to_room` sets ±inf.  See §7. |

---

## 9. References

* **FINDINGS 9H.143** — the research log entry (format, runtime path, build, numbers).
* **`Data/LEVEL_RECORD_LAYOUT.md`** — the 72-byte unit record (the `camera_marker` data lives
  outside it, in the post-table section).
* **`Data/CUSTOM_ASSET_LOADING_FINDINGS.md`** — the custom-unit/material recipe this build uses.
* **`scripts/blender_camera_map.py`** — the probe.
* **`scripts/level_from_glb.py`** — `CAMERA_MARKER_UNIT`, `encode_unit_properties`,
  `_node_world_aabb`, `_engine_aabb`, the `camera_nodes` / `camera_markers` block, and the
  `engine_frame` branch in `record()`.
* **`scripts/build_level_mod.py`** — the `build.camera` step (including the
  keep-the-last-anchor fallback when the blend has no `NAV_camera*`), the `--camera-map`
  pass-through, and the pointer-table validator in `snap_level_to_grid`.
* **`scripts/blender_nav_map.py`** — the `NAV_camera*` collision exclusion.
* **FINDINGS 9H.144** — the 2026-11-04 04:23 wall/water update (the native
  `caverock_wall_low_2c.001` mapping and the camera fallback).
* **FINDINGS 9H.145** — the 04:39 scale fix (`quilt.scale_ignore` keeps the outer low wall out of
  the auto-scale, `quilt.keep_outside` keeps its mirror), plus the rebuilt numbers.
* **FINDINGS 9H.146/9H.147** — the superseded mirror attempts (array-rotation/negative-scale, then
  a GLB node position offset).
* **FINDINGS 9H.148** — the 05:22 blend owns the mirror (`caverock_wall_low_2c.002` Array object);
  the GLB offset is disabled.
* **FINDINGS 9H.149** — the 05:33 blend fixes `LEVEL_MIDPOINT` for the NAV mirror proxies; the
  05:47 final rebuild numbers are the current ones.
* **Commit `d733411`** — the camera implementation; **`de60cdf`** — this document.

