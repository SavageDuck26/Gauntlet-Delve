# Unit physics/collider format - decoded model (2026-11-03)

This is the evidence-backed model, not a proposal.  Each statement is marked:

* **VERIFIED** - read from bytes, decompiled code, or the engine's own docs.
* **OBSERVED** - measured in the running game (the 23:45 log / ActorProbe).
* **OPEN** - still needs decoding; do not build on a guess.

Sources: `scripts/unit_physics.py`, `scripts/physics_catalogue.py` (849 units),
`Data/physics_catalogue.json`, the 2026-11-03 23:44-23:45 `modloader.log`, the Ghidra
project (`decompile_physics_units.py`, `decompile_collision_shapes.py`,
`decompile_trailer.py`), the Stingray docs under `reference/Stingray-Docs-md`, and
`Gauntlet-Export/named/global.physics_properties`.

## 1. `.unit` container

**VERIFIED** from `glb_to_template_unit.unit_mesh_end` and `scripts/unit_physics.py`:

```
uint32 signature = 0x00010090
uint32 mesh_count
per mesh:
  uint32 vertex_buffer_size
  bytes[vertex_buffer_size]
  8 bytes padding
  uint32 vertex_count
  uint32 vertex_stride
  uint32 element_count
  element_count * 17-byte element descriptors
  12 bytes padding
  uint32 total_index_count
  uint32 index_buffer_size
  bytes[index_buffer_size]
  uint32 shape_count
  shape_count * 16-byte submeshes:
      material_index, index_offset, index_count, shape_index
  7 * float32 mesh bbox
  uint32 material_count
  repeated: uint32 name_len + bytes[name]
then the trailer
```

The 16-byte "shapes" in the mesh block are **render submeshes**, not physics shapes.  The
submesh table is part of the mesh block, not the trailer.

## 2. Trailer

**VERIFIED** (`scripts/unit_physics.parse_trailer`; FINDINGS 9H.114):

```
trailer+0       u32 section-1 count + elements   (skeleton/animation; 0 = static)
trailer+4       u32 section-2 size
trailer+8       section-2 physics blob, size bytes
trailer+8+size  u32 section-3 actor-table count
                actor_count * (u32 inline, u32 subcount, subcount * u32)
                data table / nav string / 32-byte footer
```

The blob starts at trailer+8, not +16.  The section-3 entries are the **trailer actor
table**; they are not the mesh submeshes.  The suffix contains the thin hashes the engine
resolves through `global.physics_properties` and the nav string.

## 3. Physics blob

**VERIFIED** header (all measured blobs):

```
+0x00 u32 0
+0x04 u32 shape/actor count
+0x08 f32 0.966667  (29/30)
+0x0c u32 blob size
+0x10 u32 0
+0x14 u16 1, u16 32767  (quantisation 1/32767)
+0x18 int16 body
```

The body is fixed-point, and the findings measured normals at +/-1.0, extents in the
0.0625 family, and the 966 word at ~0.0295 near the 0.025 skin (9H.46).  **OPEN:** the
int16 body has not been decoded into shape records.  FINDINGS 9H.49 shows that editing the
int16 words barely changes the collider and that the type word in the tail is not the
engine shape type, so the body must not be treated as an authorable collider yet.

## 4. Global physics properties

**VERIFIED by file presence and hash search** in
`Gauntlet-Export/named/global.physics_properties` (2356 B compiled SJSON):

| name | 32-bit thin hash | offsets in the file |
|---|---|---|
| `stone` | `0x69bf6007` | 0x78 |
| `default` | `0xf2760503` | 0xcc, 0x434, 0x900 |
| `floor` | `0x1c4a239b` | 0x14c, 0x540 |
| `no_collision` | `0x4f2c2bc5` | 0x1c4, 0x5e0 |
| `wall` | `0x94238af4` | 0x2cc, 0x720 |
| `damageable` | `0x99e8ba85` | 0x314, 0x75c |
| `static` | `0x072ce5ba` | 0x480 |
| `dynamic` | `0x3995d055` | 0x4a4 |

The Stingray docs define the five sections of this file:

```
materials = {...}
collision_types = {...}
collision_filters = {...}
shapes = {...}
actors = {...}
```

and, for a shape template:

* `collision_filter = "default"`
* `disable_collision = false`
* `disable_raycasting = false`
* `disable_response = false`
* `disable_scene_queries = false`
* `sweep = false`

`no_collision` occurs in both the collision-filter region (0x1c4) and the shape-template
region (0x5e0).  The shape entry has a non-zero flag word at +4 (the `default` shape entry
at 0x434 has zero).  **OPEN:** the exact bit assignment for `disable_collision` vs
`disable_scene_queries` has not been decoded; the docs keys did not match as either 32-bit
thin or 64-bit full murmur hashes in this compiled file.  Do not assume a bit.

## 5. Actor/shape descriptors and the engine path

**VERIFIED by Ghidra**:

* `FUN_0042d35d` - unit-resource loader; creates a 0x340-byte `MeshGeometry` per mesh block.
* `FUN_00423170` - `MeshGeometry` constructor.  It creates named **`physics_data`**
  subobjects (`PTR_FUN_007475f0`) and initialises 0x80-byte regions.
* `FUN_0045b5b0` - creates the physical actors:
  * `unit_resource+0xbc` = static actor count;
  * `unit_resource+0xc4` = array of actor/shape descriptors;
  * descriptor `+0x38` = enabled byte;
  * `FUN_0045a6d0` creates an engine actor for an enabled descriptor;
  * after that, `unit_resource+0xcc/+0xd4` are constraint/extra actor records, and
    `unit_resource+0x108` is the dynamic-actor list.
* `FUN_0045a6d0` - shape creation from descriptor `+8`, copying a **0x40-byte record**
  (`local_1d0+0x18`, index `local_1cc * 0x40`) and calling the shape constructor.
* `FUN_0045c220` - consumes a list of actor references, loads each descriptor's `+8`,
  reads the same 0x40-byte record, validates **three vectors at offsets 0/4/8**, and calls
  `FUN_0045a890`/`FUN_0067f250`.
* `FUN_0045a890` - actor creation core; `actor+0x54` is the shape object; the shape type
  word at `piVar3[1] == 5` selects a special path (the type-5 shape).

**OBSERVED** 0x40-record shape: `Actor.shapes` reports `type=3` for the static mesh boxes.
**OPEN:** the exact field layout of the 0x40 record (three vectors are known; the rest of
the 16 dwords and the type/flag words are not).

## 6. The fallback mesh actor - the missing half

**OBSERVED in the 23:45 run**.  `TargetAlignmentGuard` logged 53 target hashes.  Every one
resolves through the deployed manifest to a custom visual unit (`plank`, `plank_N`,
`standing_plank_N`, `wood_support`, `double_chain`, `caves_water`).  For every one:

```
unit_path=nil  settings_path=nil  actors=1
actor[0] unit=#ID[same hash]  static=true  dynamic=false  shapes=1
shape[1] type=3
```

**Offline** those same units are `physics blob 0 B, actor table 0` (catalogue and
`unit_physics.py`).  But the trailer does not end there: the **0x48 actor-object array** is
still present (section 6.5).  The correct statement is:

**A zero-length blob / zero-entry 20-byte actor table is NOT "no collision".  The unit's
own 0x48 actor object remains; it is a static actor using the `default` shape template and
the `ignore` collision filter.  The default shape uses the mesh, so the result is a static
type-3 box of the render mesh bbox / 2 + 0.025.**

The size law is confirmed by the floor: the floor mesh is 8x8 and ActorProbe measured
`(4.025, 4.025, 0.025)`.  The catalogue's `box_collider_half_scale1` is that actor's size
for every unit.  **OPEN:** the log records type only; the first run with half-extents in the
guard will confirm each custom unit's size directly.


## 6.5 The trailer does not end at the 20-byte actor table

**VERIFIED from `FUN_00422760` and the actual unit bytes.**  The reader order is:

```
FUN_00418970   byte array          unit+0x98   <- physics blob (section 2)
FUN_004206e0   u32 count + 20-byte actor table  unit+0xac
FUN_00421f20   u32 count + node transform records unit+0x1b4
FUN_00420300   u32 count + 0x48-byte actor objects unit+0xbc/+0xc4
FUN_00420390   u32 count + 0x108-byte objects
FUN_00420150 / 004201e0 / 00420270 / 0041ff10 / 004200c0   more object arrays
FUN_00420e80   u32 count + variable records       unit+0xcc
FUN_00420f00   u32 count + records                unit+0xdc
FUN_00420620   u32 count + 36-byte records        unit+0x158
FUN_00420790   u32 count + 20-byte records        unit+0x180
...
```

`unit_physics.py` stops after the **20-byte** table.  The **0x48 object array** is the
actor list the engine instantiates; `FUN_0045b5b0` reads its count at `unit+0xbc` and
descriptors at `unit+0xc4`.  This is why a trailer with `blob 0 B, actor table 0` still has
one static actor.

### Actual bytes of the 0 B standing plank

After the 20-byte table (at trailer+0xc):

```
+0x0   u32 2                      node-transform count
+0x4   2 * 0x80 bytes             two node records: 0x40 field block + 0x40 matrix
+0x10c u32 1                      actor-object count
+0x110 0x14-byte serialized actor object
+0x124 actor hash table (the object's two indices resolve here)
```

The serialized object is 0x14 bytes; the 0x48-byte object is the runtime allocation
(`FUN_00423100`).  The stream:

```
+0x00 0x04a02088   actor/name hash (open exact meaning)
+0x04 1
+0x08 1            index A (resolved through the table)
+0x0c 0            index B (resolved through the table)
+0x10 0x21
```

The hash table after the object array contains the resolved names.  For the 0 B standing
plank (offsets relative to the object start):

```
+0x18 0x4592d5b3   table key
+0x1c static       actor template   (hash +0x08)
+0x20 0x4592d5b3   table key
+0x24 0
+0x28 1
+0x2c 1
+0x30 default      material[1]      (hash +0x1c)
+0x34 ignore       material[2]      (hash +0x20, NOT referenced)
```

The object stream's **third word is the material index** (1 -> `default`/`stone`,
2 -> `wall`) and the **fourth is the actor index** (0 -> `static`).  The blocker proves
this: its objects use 1/2 and its material table is `stone`/`wall`.  The actor is a
static box wearing the `default` **material**; `ignore` is the nav value and is index 2,
which the standing plank does not reference.  The real no-collision value is the global
`no_collision` material (thin 0x4f2c2bc5) in the material slot, not `ignore`.

**One object per mesh block.**  The count is 1 for the one-mesh standing plank, 1 for the
one-mesh walkable proxy, and **2** for the two-mesh blocker proxy.  The blocker's two
streams are `0xf5ea5a41,1,1,0,0x21` and `0x783c7d45,2,2,0,2`; its table resolves
`static`/`stone`/`wall`.  This is the same "two actors for two mesh blocks" observed in
ActorProbe, now with the actual bytes.  The 20-byte table before the node transforms is a
shape-index table, not the actor list.

**The actor object stream is 0x14 bytes** and its five words are:

```text
+0x00  node hash          standing/walkable 0x04a02088
+0x04  block / sub-index  1 or 2
+0x08  MATERIAL index     1 -> default/stone, 2 -> wall
+0x0c  ACTOR index        0 -> static
+0x10  flags              0x21 for the static actor, 0x02 for the second blocker
```

The **20-byte table before the node transforms is a shape-index table, not the material
or actor table**.  The real material/actor table is the **hash table after the object
array**:

```text
hash +0x08  actor template   static  (0x072ce5ba)
hash +0x1c  material[1]      default (0xf2760503) / stone (0x69bf6007)
hash +0x20  material[2]      floor (0x1c4a239b) / wall (0x94238af4) / ignore (0x4bacc45a)
```

The object stream's third word is the **material index**, and the blocker proves it:
its two objects use `1`/`2`, and its table entries at +0x1c/+0x20 are `stone`/`wall`.
The standing plank's material index is `1` -> `default`; its `ignore` entry is index `2`
and is **not referenced**.  That is why every previous `strip_physics` rewrite of
`ignore` left the unit colliding.

The length-preserving no-collision change is therefore:

```text
hash +0x1c: default/stone -> no_collision (0x4f2c2bc5)
hash +0x20: floor/wall/ignore -> no_collision
```

The actor template at +0x08 (`static`) is left intact.  This is what
`scripts/build_own_units.strip_physics` now does after it locates the hash table with
`unit_physics.parse_trailer_sections`; the older code only rewrote the unreferenced
`ignore` entry and the nav text.

The `no_collision` shape-template entry in `global.physics_properties` has flags
`0x00000002`; the `default` shape entry has `0x00000030`.  `FUN_0068f910` /
`FUN_0068f8d0` / `FUN_0068f8a0` / `FUN_0068f870` read bits 5, 5/0, 3 and 2 of the
per-mesh-block property flags (the wrapper vtable at 0x781d94); those are separate from
the material name and are still being mapped.

The 0x40 records in `FUN_00421f20` are **node transforms (matrices)**, not shape boxes.

The actor shape is built as follows: `FUN_0045a6d0` resolves the object's node hash,
wraps the descriptor (`FUN_0068f850`), and calls the world backend vtable `0x782220`
slot `+0x38` (`FUN_006a7030`); the backend's switch creates sphere/box/capsule shapes
via slot `+0x58` (`FUN_006a9650`) and the actor via slot `+0x3c` (`FUN_006a9e20`).
The observed actor shape type `3` is a **box** (the `default` shape template), not a
mesh hull.  The int16 blob is physics-unit configuration; it is not the collider hull.


## 7. What the target-lock log proves about the guard

The guard's `World.load_level` install trigger is correct: the 23:45 log shows

```
[TargetAlignmentGuard] waiting ... World.load_level trigger armed
[TargetAlignmentGuard] hooks installed after TargetAlignmentAux loaded
```

and then it logs the 53 targets instead of crashing.  It returns `PRIO_IGNORE` for a unit
with no settings; it does not claim the unit is physically absent.  This is a safety net,
not the collision-model fix.

## 8. Open decode targets (after this pass)

Resolved in this pass:

1. **Actor source**: `unit+0xbc/+0xc4` is the **0x48 actor-object array** read by
   `FUN_00420300` from the trailer after the 20-byte table and node transforms.  A 0 B
   unit still has one object; there is no engine invention.
2. **0x40 record**: it is a **node/actor transform matrix**, copied by `FUN_0045ac30`,
   `FUN_00421f20` and `FUN_0045a6d0`; it is not a shape extent record.
3. **Actor object stream (0x14)**: `node_hash, block, material_index, actor_index, flags`.
   The blocker's `1`/`2` resolve to `stone`/`wall`, proving the third word is the
   material index and the fourth is the actor template index.
4. **Material/actor table**: it is the hash table AFTER the object array, not the 20-byte
   table before the node transforms.  `static` is at +0x08; materials are at +0x1c/+0x20.
5. **No-collision**: replace the referenced material entries with the global
   `no_collision` (thin 0x4f2c2bc5), leaving `static` intact.  `strip_physics` now does
   this.  The old `ignore` rewrite was a decoy.
6. **Global shape flags**: `no_collision` shape entry flags = 0x00000002; `default` =
   0x00000030.  `FUN_0065bad0` returns property record +4; the per-mesh-block wrapper
   vtable 0x781d94 reads bits 5, 5/0, 3 and 2.
7. **Actor shape**: `FUN_0045a6d0` -> wrapper `FUN_0068f850` -> world backend vtable
   0x782220 +0x38 (`FUN_006a7030`) -> shape slot +0x58 (`FUN_006a9650`) / actor slot
   +0x3c (`FUN_006a9e20`).  The observed type 3 is a **box**, not a mesh hull.
8. **Blob**: the int16 body is physics-unit configuration, not the collider hull.

Still open:

1. **Per-mesh-block flag names**: which user-facing flag bit 0/2/3/5 corresponds to
   `disable_collision`, `disable_scene_queries`, etc.
2. **Shape switch types**: name every case in `FUN_006a7030` beyond the observed
   sphere/box/capsule paths.
3. **Parser search**: fixed by adding `no_collision` to the accepted table names.  The
   patched and stripped walkable/blocker/standing units now parse with the same object
   arrays and a `static` + `no_collision` table.
4. **Deployment**: done and **CONFIRMED IN GAME 2026-11-04**.  `arena_mod/templates/
   nocollision.unit` was regenerated with the material rewrite, and the rebuilt quilt_test
   `CustomRunLevel` (442 records, bundle 8,080,254 B packed, `check_deployed_bundle.py` OK)
   collides correctly: the original NAV masters and every mirror all collide, and only the
   walkable/blocker proxy units collide.  The 55 visual units resolve `no_collision`.

Game behavior WAS changed and is confirmed working: `scripts/build_own_units.py` writes the
corrected material table, the deployed build's visual units resolve `no_collision`, and the
original NAV masters plus their mirrors all collide.  See section 10 for the physics-unit
record-vector decode that continues from here.


## 9. Authoring-side: a NAV master keeps its original box (9H.139)

This document describes the unit's own physics.  One level-authoring rule sits on top of it
and has bitten the collision build: the collision map's node walk skips `gauntlet_master`
nodes so a LIB_ palette source is not placed twice.  A NAV marker is a collision input, not
a palette source, so its master must emit its own box as well as its mirrors.  When the skip
applied to NAV masters, the original rail markers (`NAV_Rail Blocker_cbb`,
`NAV_Rail Blocker_cbb.001`) vanished from the proxy map and only the `_mirror_*` copies
collided.

`scripts/collision_map.py:placed_nodes()` now exempts `gauntlet_nav` from the master skip.
The change affects collision records only: `level_from_glb.py` still skips NAV nodes as
VISUAL units, so the original's box arrives as a proxy record without a stray mesh.  In the
quilt_test rebuild the blocker primitives went 4 -> 6 (four mirrors plus the two masters)
and the level went 440 -> 442 records.  If a future build shows a box at a mirrored position
only, check the collision summary's family list for the original master's family before
touching the unit's physics.

**CONFIRMED IN GAME 2026-11-04.**  The deployed 442-record build collides on the original
NAV masters and every mirror.  Nothing in this document needs to change for the current
build; the sections below are decode evidence for the next step.


## 10. The physics-unit record vectors (`FUN_0065b2b0`)

**VERIFIED by Ghidra 2026-11-04.**  The physics unit is not a single record list.  Its
deserializer `FUN_0065b2b0` (caller `FUN_0065bd50` -> `FUN_006aba30` -> `FUN_006a3cf0`)
reads, in order, **four record vectors**, **two flat u32 arrays**, then the **actor table**.
Every vector header is the same three dwords:

```text
+0x00  count
+0x04  capacity
+0x08  element data pointer
```

The element readers take the destination in ECX and the stream as the stack argument; the
count dword is read from the stream first, then the storage allocator grows the vector.

| # | reader | stride | element reader | storage allocator |
|---|---|---|---|---|
| A | `FUN_0065ae70` | **0x1c** (28 B, 7 dwords) | `FUN_0065b1a0` | `FUN_0065b9d0` via `FUN_0065b7e0` |
| B | `FUN_0065af20` | **0x20** (32 B, 8 dwords) | `FUN_0065b100` | `FUN_0065ba50` via `FUN_0065b870` |
| C | `FUN_0065ad10` | **0x24** (36 B, 9 dwords) | `FUN_0065b000` | `FUN_0065b8f0` via `FUN_0065b6b0` |
| D | `FUN_0065adc0` | **0x18** (24 B, 6 dwords) | `FUN_0065b100` | `FUN_0065b960` via `FUN_0065b760` |

Allocator defaults (the values a fresh element starts with):

```text
A  0, 0.1f, 0.1f, 0.2f, 1000.0f, 0, 0        (dword 6 unread -> stays 0)
B  0, -, 0, -, 0, 0, 0, 0                    (dwords 1 and 3 are padding)
C  0, 0, 0, 0.1f, 0, 0, 0, 0.01f, 0.05f      (dword 8 unread -> stays 0.05f)
D  0, -, 0, 0, 0, 0                          (dword 1 is padding)
```

What each element reader actually fills:

```text
A  FUN_0065b1a0: dword 0, dword 1, dword 2, dword 3, dword 4, dword 5
B  FUN_0065b100: two u64s.  Called on elem+0x10 -> dwords 4..7; the outer loop pre-reads
   dword 0 and dword 2.
C  FUN_0065b000: dword 0, dword 1, dword 2, a vec3 at +0xc (dwords 3,4,5), dword 6, dword 7
D  FUN_0065b100: two u64s.  Called on elem+8 -> dwords 2..5; the outer loop pre-reads dword 0.
```

`FUN_0041f720(stream, dest)` reads a **vec3** (three dwords), so element C's `+0xc` is a
3-float vector.  Element C's default family `0.1 / 0.01 / 0.05` is the **material/filter**
record.  Element A's default family `0.1 / 0.1 / 0.2 / 1000.0` is the largest element and the
candidate for the **primitive/shape** record; its 28-byte size matches the trailer blob's
28-byte records, but the blob carries a 24-byte header and is read as raw bytes by
`FUN_00418970`, so that alignment is **OPEN**.

The two flat arrays are read by `FUN_00420570`: a count dword then that many u32 values
(stride 4).  The final structure is the **actor table**, read by `FUN_004206e0`:

```text
u32 count
count x 0x14-byte entries:
    +0x00  u32 key
    +0x04  Array<u32>  (its own count dword then that many u32 values)
```

`FUN_004206e0` is called from **both** `FUN_0065b2b0` and the `.unit` trailer reader
`FUN_00422760`, so this is the trailer's "20-byte actor table" - which confirms
`unit_physics.parse_trailer`'s `inline` + `values` model exactly.

### Actor creation from the vectors (`FUN_0045c220`)

`FUN_0045c220` (caller `FUN_0045c480`) walks **two u32 ranges** and creates an actor per
resolved value:

```text
index = FUN_0045c4d0(value)                 hash -> index, 0xffffffff = miss
count = *(u32 *)(*(int *)(param_1 + 0x14) + 0xbc)      static actor count
if (index < count)
    name = *(u32 *)(*(int *)(*(int *)(unit + 0xc4) + index*4) + 8)   descriptor+0x08
else
    name = *(u32 *)FUN_0068f5a0(index - count)
node = FUN_00672d70(name)
record = *(int *)(node + 0x18) + local_c * 0x40         the 0x40-byte transform
```

It creates the actor only when all three basis-vector lengths are non-zero, then calls
`FUN_0045a890(index, 1.0f)` and `FUN_0067f250(0)` for the first range / `FUN_0067f250(1)`
for the second.

**VERIFIED:** `unit+0xbc` is the static actor count, `unit+0xc4` the descriptor pointer
array, `descriptor+0x08` the node/name hash, and the 0x40-byte node record is indexed as
`local_c * 0x40`.  **OPEN:** the meaning of the `0` vs `1` argument to `FUN_0067f250` (the
two-range split is a candidate for the actor shape group/type selector), and whether the
trailer blob's 28-byte records are the same struct as element A.



