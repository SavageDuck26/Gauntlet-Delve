# Collision authoring research

_Started 2026-11-03 after the NAV build crashed.  Findings 9H.125._

## Status

- **WORKING AND CONFIRMED IN GAME (9H.139/9H.140, 2026-11-04):** 442-record quilt deployed
  and verified (406 custom + 36 native).  The oriented proxy map has 42 records: 36 walkable
  planes plus six blockers, now including the original `NAV_Rail Blocker` masters and their
  mirrors.  Bundle 8,080,254 B packed / 8,836,522 B unpacked, 64 resources,
  `check_deployed_bundle.py` OK.  In game: the original NAV masters AND every mirror collide;
  the 55 custom visual units resolve `no_collision`.  This is the current working build - no
  further collision change is needed unless the level changes.
- The last **bootable** quilt before the collision work was deployed again: 400 records
  (364 custom + 36 native),
  06:13:11, `check_deployed_bundle.py` OK.  The NAV block is not in the level.
- The 05:58 crash was **not** the missing-native-resource failure of 9H.124.  Both NAV unit
  resources were present and byte-exact.  It was `0xC0000005`, read at `0x34`, RVA `0x270266`
  (`mov edx,[esi+0x34]`) in `FUN_00670190`: the **material manager argument is NULL**.
- `gameobjects/level_editor/invisible_walkable` and `unwalkable` are **editor-only authoring
  units**, not normal renderable props.  Their mesh blocks use `m_collision_area` / `lambert1`;
  placing them as ordinary level units reaches the material resolver with no manager.  Copying
  the bytes solves resource lookup, not this loader contract.  Stop using them as level units.
- **Deployed 08:05:27 (9H.127):** normal bodies + the editor trailers.  Walkable is an 8x8
  plane with `m_caverock_floor_01`; blocker is a 1x1x1 box in x/y [0,1], z [-1,0] with
  `m_planks`.  Level: 414 records; bundle 8,101,312 B; verification OK.
- **Deployed 08:14:24 (9H.128):** the same proxies, with the old `_cbb` collision-box map OFF,
  because the author reported a cube stack over the scene.  Verification OK; the next launch
  should log the proxy actor shapes.
- **Deployed 08:23:12 (9H.129):** `templates.none` is now the blob-8 / zero-actor
  `pile_small`; unmarked props and both chain families no longer get floor colliders.
  `Elevator Chains` was manually rewrapped (no GLB master).  Spawn now uses the resolved
  `NAV_Planks_walkable` node at z 5.595 instead of the old z 2.03 fallback.
- **Deployed 08:28:20 (9H.130):** `pile_small` was a PICKUP and leaked its gold flow into every
  unmarked prop (walking into them collected gold).  `templates.none` and both chain overrides
  now use `equipment/elf/weapon03` (`blob 8`, `actor table []`, no pickup strings).  Chain
  resources read back blob 8 / 0 actors; verification OK.
- **Deployed 09:05:01 (9H.131):** the 08:28 build crashed on quilt load at `0x28452E`
  (`push dword [esi]`, `esi` = `DAT_007b4e6c` = the `animation_blender` singleton).  The path
  is `FUN_0045ac30` -> `FUN_00428b90` -> `FUN_00685f40` -> constructor `FUN_006844b0`, entered
  because the template resource has `[+0x168] != 0` (skeleton/animation).  `weapon03` has
  **trailer section-1 count 1**; the static floor has 0.  Section 1 is separate from the actor
  table, so 9H.130's blob-8 / 0-actor check missed it.  `pile_small` is also section-1 = 1.
- **The `none` template is now a corrected stripped floor, not a shipped unit.**
  `scripts/build_own_units.py:strip_physics()` was reading the blob at `trailer+16` and the
  actor count at `+12`; the verified layout is blob at `+8` and actor count at `+8+size`.
  It now removes the whole blob (size -> 0, matching light/skydome/light_proxies), removes the
  actor-table entries with the count, rewrites both the ASCII nav word and its thin hash to
  `ignore`, and (9H.137) rewrites the real material table after the object array to
  `no_collision`.  It refuses a section-1 != 0 template outright.
  Output: `scripts/arena_mod/templates/nocollision.unit` (1470 B, 1 mesh, section-1 0,
  **0 B physics**, actor table 0, nav `ignore`).
  All 55 generated visual units use it; the only colliders in the custom level are the 14
  native NAV proxy placements (walkable 80 B / 2 shapes, blocker 108 B / 3 shapes) and the
  36 native records.  Bundle 8,080,406 B, verification OK.
- **Deployed 23:15 (9H.133):** the runtime AABB test was far off; switched to ORIENTED PROXY
  UNITS.  Two zero-area line-body units (walkable floor hull 8x8x0; blocker wall hull
  4.003x1.16x6) are placed as level records with exact rotation/per-axis scale; the proxy map
  is PRE-grid and `snap_level_to_grid` transforms it with the level.  40 records (36 walkable
  + 4 rail), level 440 records, bundle 8,080,254 B, verification OK.  All 55 visual units are
  forced `role none`; the old runtime Lua data was removed from the game.  The rail box is the
  marked `NAV_Rail Blocker` proxy volume, so a wrong rail means the marker volume is wrong.
- **Decoded 23:45 (9H.136), corrected 00:45 (9H.137):** the trailer does not end at the
  20-byte actor table.  It has a 0x14-byte **actor object stream**, one object per mesh
  block, followed by the real material/actor hash table.  The five object words are
  `node_hash, block, material_index, actor_index, flags`; the blocker proves the third
  word is the material index (`1` -> stone, `2` -> wall).  The **20-byte table before the
  node transforms is a shape-index table**, not the material table.  The material table is
  the hash table after the object array: `static` at +0x08, `default`/`stone` at +0x1c,
  `floor`/`wall`/`ignore` at +0x20.  The standing/walkable material index is 1 -> `default`;
  their `ignore` entry is index 2 and is **not referenced**.  That is why every old
  `strip_physics` rewrite of `ignore` left the unit colliding.  The length-preserving
  fix is to rewrite hash +0x1c/+0x20 to `no_collision` (global 0x4f2c2bc5), leaving the
  `static` actor template at +0x08 intact.  `strip_physics` now does this with
  `unit_physics.parse_trailer_sections`.  The int16 blob is physics-unit configuration,
  not the collider hull; the actor shape type 3 is a box.  **Deployed 2026-11-04 00:38**
  with the regenerated `nocollision.unit` template: CustomRunLevel 8,080,226 B, md5
  20c74448e6de8652bec05a860b6fdd6d, `check_deployed_bundle.py` OK.  The visual units now
  resolve `no_collision`; the walkable/blocker proxy units still collide by design.
  In-game target-lock log verification is pending.
- **Deployed 00:46 (9H.139):** the NAV *master* bounding boxes are back.  The collision map
  was dropping `gauntlet_master` NAV markers (`NAV_Rail Blocker_cbb`,
  `NAV_Rail Blocker_cbb.001`), so only their `_mirror_*` copies collided and the original
  rail/plank markers vanished.  `placed_nodes()` now exempts `gauntlet_nav` from the master
  skip.  Rebuild: 6 blocker boxes from 6 nodes (was 4), 42 proxy records (36 walkable +
  6 blockers), level 37,760 B / 442 records (was 440), bundle 8,080,254 B packed /
  8,836,522 B unpacked, 64 resources, verification OK.  The masters' records sit at their
  own transforms (x 19.933 and 37.025), distinct from the four mirrors (x 1.423 / 19.3 /
  54.902 / 36.392), so the original rail boxes are now in the level; in-game confirmation
  is **CONFIRMED IN GAME 2026-11-04**: the original masters and every mirror collide.  The
  reported "only the mirrors drew" symptom belonged to the dropped-master build, not this one.
## Runtime route (2026-11-03, FINDINGS 9H.132)

The template/blob routes all answer "which native collider does this object wear?".  The
author's rule answers "where is this object and what shape is it?":

* `_walkable` -> split the mesh into 4-vertex planes; each is a thin box whose top face is
  the visible surface.
* `_cbb` -> one bounding box at the placed object's own bbox/orientation.

`scripts/collision_map.py` extracts those primitives from the GLB in the LEVEL's final frame
(the same `--mesh-frame`/`--placements-frame`, quilt cull, and grid as the level), and
`scripts/build_collision_map.py` writes a Lua manifest.  The
`GauntletModLoader/mods/functions/CollisionAuthoring` mod spawns it at level load with
`PhysicsWorld.spawn_box`; no unit, template hull, blob, material, or visible proxy body.

**Bindings (disassembly, 9H.132).**  `spawn_box` is `0x004E1430`, `spawn_plane` `0x004E1890`,
`spawn_sphere` `0x004E1D20`.  Box/plane read a world, two `Vector3`s, and optionally three
strings (physics-properties, collision filter, material); sphere reads a world, one vector,
and a number.  The shape constructors copy the FIRST explicit argument into the size field,
so the evidence is `spawn_box(world, position, half_extents, ...)`; the in-game
`CollisionProbe` settles it, because the decompiler cannot name the actor-transform slot
cleanly.

**Proven offline (2026-11-03):** the 16-triangle NAV staircase recovers as 8 quads (4 exact,
4 trapezoids; `--slice 8` -> 36 strips, every source vertex covered, 0 misses); the current
`export.glb` cull gives 136 `_cbb` boxes (Plank / Standing_Plank / Wood Support) and every
mesh-bbox corner is inside its box (0 misses); `--selftest` covers quad/cube/lone
triangle/grid/90-degree yaw; the Lua mod spawns the 136-box table against a mocked engine.

**Limits:** `spawn_box` takes no rotation, so the runtime uses the world AABB.  A 90-degree
yaw is exact; a 45-degree or sloped box is `aabb_approx` and over-covers.  A trapezoid cannot
be one box; `--slice N` bounds the error to ~1/N and a true trapezoid/triangle still needs the
blob writer (9H.45 / 9H.114 route 2).  Strict mode refuses rather than silently over-covering.
`spawn_plane` may be an infinite plane; do not use it for a bounded quad until measured.

**Enable it:** set `build.collision.mode` to `runtime`, disable `build.nav` (two systems in
one level is 9H.128), rebuild, and run `install.sh --with-mods` so the generated
`mods/functions/CollisionAuthoring/data/<level>.lua` reaches the game.  The quilt config ships
this block OFF.

## Oriented proxy route (2026-11-03, replaces the runtime AABB for the quilt)

The in-game test of the runtime route showed the expected limit: `spawn_box` takes no rotation,
so a yawed stair step or a sloped rail became a world AABB that over-covered it.  The proxy
route writes the SAME primitives as **level records**, not runtime actors:

* `scripts/build_collision_proxy_units.py` builds two units from native fitted trailers:
  `collision_walkable_proxy` (floor template 8x8x0, 108 B / 3 shapes) and
  `collision_blocker_proxy` (wall template 4.003x1.16x6, 136 B / 4 shapes).
* Their body is a **collinear (zero-area) triangle** running along the template hull diagonal.
  It rasterises nothing, but its bbox equals the template hull exactly, so the body and the
  template agree about the box; no visible proxy body.
* `build_collision_map.py --proxy-map-out` turns each primitive into
  `scale = (2*half - 2*SKIN) / hull_extent` and
  `position = primitive_centre - R*(scale*hull_centre)`.  A floor hull axis of zero uses
  scale 1 and the engine's 0.025 skin for the thin walkable box.
* `level_from_glb.py --proxy-map` appends those records BEFORE `snap_level_to_grid`, so the
  proxy gets the same piece transform as the visual level.  No `spawn_box`, no argument-order
  probe, no runtime data file, no AABB fallback.
* `build.collision.mode = "proxy"` in the quilt config; `build_own_units.py --force-none`
  guarantees every visual unit is `role none` (55/55 in the 2026-11-03 build).  The only
  custom colliders are the 40 marker records: 36 walkable strips + 4 rail boxes.

**NAV MASTERS KEEP THEIR ORIGINAL BOX (9H.139, 2026-11-04).**  The collision map's node
walk skips `gauntlet_master` nodes so a LIB_ palette source is not placed twice.  A NAV
marker is not a palette source, so its master must still emit its own box; the original
rail markers `NAV_Rail Blocker_cbb` and `NAV_Rail Blocker_cbb.001` carry both
`gauntlet_master` and `gauntlet_nav` and were being dropped, leaving only their mirrors
(`_mirror_x`, `_mirror_xy`, `_mirror_y`) colliding.  `placed_nodes()` now exempts
`gauntlet_nav` from the master skip, so a NAV master contributes its original box and its
mirrors keep theirs.  This changes the collision records only: the level builder still skips
NAV nodes as VISUAL units, so no extra mesh appears.  If a build still shows a rail or plank
box at a mirrored position only, check the collision summary's family list for the original
master's family; `include_masters` remains the blunt opt-in for "every master, visual or not".

**What this does and does not fix.**  It makes the collider's rotation/scale/centre exact
relative to the marked primitive; the offline self-test reconstructs both centre and half
extents to 1e-5.  It does NOT move the marker: the four `_cbb` boxes are the bbox of the
`NAV_Rail Blocker` proxy volumes (three ~20.5 x 0.32 x 3.63 vertical, one ~18.9 x 0.32 x 0.32
horizontal).  If a rail is still in the wrong place, the `NAV_Rail Blocker` proxy is in the
wrong place/size in Blender, or the author meant to mark the visual rail object instead.  The
same applies to `_walkable`: the collider follows the NAV proxy mesh, not the visible planks,
unless the visible plank tops are marked.  The 32 sliced trapezoid strips are still an
approximation of the NAV staircase; raise `slice` for smaller steps.

**Native walls are the remaining unmarked colliders.**  The 14 + 14 `caverock_wall_*` records
and the six torches are the GAME's units, placed with material 0 and their own compiled
colliders; they are not built by this toolkit and are not affected by `--force-none`.  If the
author wants those walk-through too, they have to be replaced by no-collision custom copies
(build them from their meshes with the `none` template and bind their native material), which
is a separate change.




## What the unit carries

A `.unit` body is `[signature][mesh_count][mesh blocks...][trailer]`.  The trailer is:

    u32 section1_count
    u32 physics_size
    physics_size bytes          <- THE COLLISION DATA
    ... data table / nav string / 32-byte footer

The physics data starts with a 24-byte preamble:

    u32 0
    u32 shape/record count
    f32 scale                 (often k/30: 0.966667, 0.366667, 1.333333, ...)
    u32 physics_size
    u32 0
    u16 1
    u16 32767

For the **simple primitive blobs**, the rest is exactly `28 * count` bytes:

    80 B  = 24 + 2*28      50 units share one 80 B blob (cloth_05, invisible_walkable,
                           plank_thick)
    108 B = 24 + 3*28      73 units share one 108 B blob (lich shadowbolt, caverock_floor)
    136 B = 24 + 4*28      walls / shockwaves / weapons
    164 B = 24 + 5*28      gib skulls
    192 B = 24 + 6*28      chests
    220 B = 24 + 7*28      pillars / turkey_gold
    248 B = 24 + 8*28      ability shapes

`count` matches the actor table's shape-value count.  **The small blobs are shared shape
templates, not per-mesh geometry** - 73 units with completely different meshes use the same
108 B blob.  This is why editing a blob's words did not give 9H.49 a custom face collider: the
visual mesh is never the collider.

**Complex blobs are variable-length**, not `24 + 28*count`:

    chest_locked                    1626 B / count 19
    boss_morak_sword_shards         3138 B / count 9
    blood_money                    22164 B / count 36
    spawner_beam                    7562 B / count 46

Those extra bytes are the variable collision stream.  `scripts/unit_physics.py` reads the
preamble and actor table, but does not decode the stream.  The 28-byte records are not public
`PxTriangleMesh` data and the words are not raw XYZ; their fixed-point/flag meaning is open.

## Source model

`reference/Loremasters-Armoury-main/*.physics` and the Stingray docs show the authoring schema:

    actors = [{ enabled, mass, name, node, template,
                shapes = [{ material, shape, template, type }] }]

`type = "convex_computed"` means the engine computes a convex hull from the named mesh **at
resource-compile time**.  The shipped trailer is the already-compiled collision.  Gauntlet does
not ship that compiler, and no `.physics` file is read at runtime.  A native pillar confirms the
difference: its render-mesh hull has 145 distinct planes, while its 220 B / 7-record trailer and
measured collider are much smaller - the blob is a compressed/decomposed representation.


## Ghidra section map (2026-11-03)

The unit deserializer is `FUN_00422760`.  It reads the body, then the trailer
sections in order.  The relevant calls are:

    FUN_00418970   byte array            at +0x98   <- the physics blob
    FUN_004206e0   u32 count + 20-byte entries at +0xac
    FUN_00420300   u32 count + object array at +0xbc
    FUN_00420e80   u32 count + variable records at +0xcc
    FUN_00420f00   u32 count + variable records at +0xdc
    FUN_00420620   u32 count + 36-byte records at +0x158
    FUN_00420790   u32 count + 20-byte records at +0x180

The 20-byte entry reader `FUN_004206e0` -> `FUN_00420570` is the actor table:
it reads a u32 subcount and that many u32 values.  This is the `[-1, 0, 1]`
table already visible in `unit_physics.py`.

`FUN_00421680`, reached from `FUN_00420e80`, is **not** the collision blob decoder.
It reads a fixed 0x80-ish record (u32, bool, u32, u32, eight vec3 values, four
u32s) and dispatches on a type at +0x7c to `FUN_004222a0` (type 0), `FUN_00421ea0`
(type 1), or `FUN_00421480` (type 5).  Those helpers read further vec3/float
fields.  This is the unit's node/transform-style data, not a triangle stream.

The actor creation path is:

    FUN_0042c620 -> FUN_0045a890 -> FUN_0045a6d0 -> world vtable +0x38

`FUN_0045a6d0` does not parse the blob.  It passes the unit's actor definition
to the world/actor vtable.  `FUN_0045b940` is the path that passes
`[unit_resource+0x38]` / `[unit_resource+0x3c]` (a pointer/count pair) to
`world vtable +0x3c`, which is the next decompile target for the shape decoder.

The Ghidra scripts used are:

    scripts/ghidra/decompile_collision.py
    scripts/ghidra/decompile_unit_sections.py
    scripts/ghidra/decompile_unit_records.py
    scripts/ghidra/decompile_collision_shapes.py
    scripts/ghidra/decompile_actor_callers.py
    scripts/ghidra/scan_blob_refs.py

## Routes

1. **Normal custom unit + native collision trailer (safe, today).**
   Build our mesh as a normal unit with `glb_to_template_unit.splice_into_template`, using a
   resident cave template such as `caverock_floor_4c_4c` (floor) or `plank_thick` (box).
   The body material must be a real resident material (`m_caverock_floor_01`, etc.).
   Collision is the template's, so this does not give arbitrary faces.
2. **Runtime Lua collider (safe, no unit trailer).**
   `runtime_lua_api.tsv` exposes `PhysicsWorld.spawn_box`, `spawn_sphere` and `spawn_plane`.
   A post-load Lua manifest can spawn static proxies from the NAV map.  There is no
   `spawn_convex` / `spawn_triangle_mesh` binding, so this is boxes/planes only.
3. **Blob writer/compiler (needed for true mesh colliders).**
   Decode the 24-byte preamble and variable shape stream, emit the actor table, and splice the
   result into a normal unit.  This is the only route to the author's own triangle/convex faces.
   It requires the engine-side shape decoder (`FUN_0045a6d0` / the `FUN_00670190` actor path) or
   the original Stingray compiler.  A hand-edited blob that is structurally wrong is a load
   crash, as 9H.49/9H.50 showed.

## Next experiments, in order

1. **Control:** one normal custom unit with a 1x1 plane body and the `caverock_floor_4c_4c`
   trailer, valid `m_caverock_floor_01` material.  Confirm the game boots and ActorProbe sees
   the shape.  This isolates the editor-unit contract from every other variable.
2. **Blob decode:** dump the complex blobs against their actor tables; find the per-record
   boundary/header in `chest_locked` (19 records) and `boss_morak_sword_shards` (9); identify
   the vertex/index stream.  Cross-check with `FUN_0045a6d0` / PhysX 3 geometry creation.
3. **Writer prototype:** re-encode one known native blob byte-for-byte, then a simple box, then
   a convex hull; test each in an isolated level.
4. **NAV re-enable:** after a normal proxy or writer exists, point `blender_nav_map.py` at the
   normal custom unit paths.  Never point it at `gameobjects/level_editor/*` again.

## What remains undecoded (2026-11-03)

The runtime route above does not need the blob.  A **true trapezoid/triangle** collider does,
and these are the concrete targets, in order:

1. **The blob consumer, not the deserializer.**  `FUN_00422760` only copies the blob.  The
   actor path is `FUN_0042c620 -> FUN_0045a890 -> FUN_0045a6d0 -> world vtable +0x38`;
   `FUN_0045b940` passes `[unit_resource+0x38]` / `[+0x3c]` to **world vtable +0x3c**, which
   is the next method to decompile.  `FUN_0042f3a0` is the unit-actor caller and
   `FUN_0068bb70` / `0068bc60` / `0068bd50` are the box/plane/sphere constructors (9H.132).
   Find the vtable at `world+0x40c` (`scripts/ghidra/find_world_physics.py`) and follow +0x3c.
2. **The 28-byte primitive record.**  `24 + 28*count` fits 80/108/136/164/192/220/248
   exactly.  The 192 B box is 6 records, and a box has 6 planes, so the leading hypothesis is
   one 28-byte half-space record (normal, distance, flags).  The int16 words have known
   landmarks (`0x7FFF` = 1.0, `0x0803` = 0.0625-ish, `0x8000` = -1.0, `0xC000` = -0.5), but
   the field order is not proven.  Test: dump every unique blob with `unit_physics.py`, pair
   each with the ActorProbe-measured shape, then re-encode the 192 B box's 6 records
   **byte-for-byte**; a correct re-encode that the engine accepts makes the record a plane and
   the writer close.
3. **The variable stream behind the primitives.**  `chest_locked` is 1626 B / 19 records,
   `boss_morak_sword_shards` 3138 B / 9, `blood_money` 22164 B / 36; those are not
   `24+28n`.  The extra bytes are the triangle/convex stream; `resource_tools/phys_blob.py`'s
   cloth-dumper strides are explicitly **not** established for a unit blob.

Until that writer exists, `--slice N` is the honest approximation for a trapezoid, and the
manifest marks every sliced/AABB box so the level cannot silently claim exact collision.



- `scripts/unit_physics.py` - preamble, blob words, actor table, named thin hashes.
- `scripts/resource_tools/phys_blob.py` - historical/partial blob notes; superseded where marked.
- `scripts/build_own_units.py` - normal custom unit builder; `--mesh-material`, templates.
- `scripts/glb_to_template_unit.py` - splice a generated body into a native trailer.
- `scripts/blender_nav_map.py` - NAV face/component map.
- `scripts/build_nav_proxy_units.py` - builds the **normal** 8x8 walkable proxy
  (`caverock_floor_4c_4c` trailer, `m_caverock_floor_01`) and 1x1 blocker proxy
  (`plank_thick` trailer, `m_planks`); these are the safe replacement for the
  editor-only units, not a true mesh collider.
- `Data/FINDINGS.txt` 9H.31, 9H.46-9H.50, 9H.114, 9H.123-9H.126.
- `reference/Loremasters-Armoury-main/*.physics` and Stingray `global_physics_properties.md`.
