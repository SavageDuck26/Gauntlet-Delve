# Gauntlet Custom Asset Loading - SOLVED

**Engine:** Gauntlet: Slayer Edition - Bitsquid / Autodesk Stingray (2015 build).
`gauntlet.exe` PE32, ImageBase `0x400000`.
**Goal:** load a custom model (crane) with a custom texture (checker) + custom
material, **without overriding** any native game asset.

**Status: * SOLVED 2026-07-05 * - full custom chain confirmed in-game:** custom
unit spawned and rendered with a custom material bound to a custom novel-hash
texture (magenta/cyan checker visible on the crane). Zero native overrides.
**See #10 for the complete working recipe.** Sections 1-9 are the historical
investigation (several of their conclusions are now known to be wrong - each is
annotated).

**The three real root causes (none of which was the novel hash):**
1. **Texture:** compiled texture resources need a **4-byte trailer** after the
   full mip chain. Ours omitted it -> GPU bring-in never completed -> stall/hang.
2. **Unit:** units need their **trailing sections** (collision actors, flow data,
   and a 32-byte footer). Our from-scratch builder emitted only the mesh -> the
   engine walked off the end -> native crash.
3. **Material binding:** a unit binds its material via the **footer hash** in its
   trailer, not the in-mesh material name string (that's just a slot label).

---

## 1. What actually works vs. what doesn't

| Thing | Result | Notes |
|---|---|---|
| Custom **unit** (novel hash `units/custom/crane_test/crane`) | [ok] loads + spawns | Units are CPU-only resources; they register and complete fine from a runtime-loaded bundle. |
| **Native-hash texture override** (ham_diff, `gameobjects/food/ham_diff`) | [ok] onlines + renders | `replace_textures_v4.py` in-place DDS swap = 100% reliable. Works because the hash is *already registered* by the base game at boot. |
| Custom **novel-hash texture** (`custom/crane_test/crane_diff`) | [X] never completes | File reads fully (`loaded==size`) but package never onlines. |
| Custom **novel-hash material** (`materials/m_crane_custom`) | [X] crashes or never completes | Hand-cloned from native `m_ham`. |

**The wall:** a *novel* (brand-new) texture/material hash never posts its
"completed" message during bring-in, so `has_loaded()` stays false forever.
A *native* hash (even with our custom bytes) works because its render-side slot
already exists.

---

## 2. Reverse-engineered loading mechanism (from `gauntlet.exe`)

Addresses are `ImageBase 0x400000`. Harness: capstone+pefile, `scratchpad/reutil.py` ([!] the `scratchpad/` harness is NOT present in this repo - historical reference only).

- **`PackageManager` (Lua, `package_manager.lua`)**: `load_package(path, flush)`.
  `is_package_online = package_infos[path] and not loading[path]`. `loading[path]`
  is cleared only when `ResourcePackage.has_loaded()` returns true (in `update`).
- **`ResourcePackage.has_loaded` @0x638240**: true only if *every* resource's
  `is_loaded` (`0x637a60`) is true. Per resource: state `[+0x38]==2/3`, **or** the
  loader progress counter `[loader+0x50] > resource.index [+0x3c]`.
- **Progress counter** `[loader+0x50]` advances **only** when the loader worker
  posts an **opcode-1 "completed" message** (`process-one` @0x635f80:
  `if msg[0]==1: inc [loader+0x50]`).
- **`ResourcePackage.flush` @0x6381f0** -> per-resource `0x6361f0`, a **busy-wait**
  that `WaitForSingleObject(sem, INFINITE)` until the worker posts that resource's
  completion. **If the completion never comes, the main thread hangs forever.**
- **Availability lookup** `0x635e80` -> hashmap at `[loader+0x48]` keyed by
  `(type, name, property@+0x68)`. On package load, `0x637aa0` looks up each
  resource here; a miss logs `"Failed loading %s named %s"` (a **release stub** at
  `0x4f9a60` - silent) and **skips** the resource.
- **Worker thread**: created @0x632480, proc `0x633100` -> loop `0x632a70`, dispatch
  `0x64fad0`/`0x64f5a0`. Producer/consumer via `EnterCriticalSection`/
  `WaitForSingleObject(INFINITE)`/`ReleaseSemaphore` (imports at
  `0x74611c/0x746120/0x7461cc/0x7461c8`).
- **`bundle_database.data`**: flat rows `{flags, bundle_hash, stream_name}` - it
  carries **no resource identities** (type/name). Rows-per-bundle != bundle's
  resource count (food_units: 189 DB rows vs 50 TOC resources), so the engine reads
  the resource count from the **bundle's own TOC header**, not the DB.

**Consequence:** for *textures/materials* the completion is posted after a
render-side (GPU) bring-in. Novel hashes never get that completion. CPU resources
(units) complete on the worker thread directly, which is why units work.

---

## 3. Bundle format (verified against working native bundles)

`replace_textures_v4.py:parse_bundle` is the authoritative parser (works 100% on
native textures):

```
[0:4]      u32 count
[4:0x104]  256-byte header region (native: non-zero; our hand-built: zeros - both accepted)
[0x104 ...]  TOC: count x { u64 type_hash, u64 name_hash }
[...]        resources, CONSECUTIVE, each:
             { u64 type, u64 name, u32 flags, u64 stream_size, u32 main_size, u32 unk }  (36-byte header)
             + main_size bytes of data      (textures/materials = raw DDS / material blob at offset 0)
```

- Resources are packed **back-to-back with NO alignment padding** (an earlier
  memory note claiming "4-byte alignment" was WRONG and caused a real bug - see 4f).
- Last zlib chunk in native bundles **is** zero-padded to 64 KB; header
  `uncompressed_size` = real (unpadded) length (so decompressed length can exceed it).
- Our texture-only bundle came out **byte-structurally identical** to the working
  ham bundle (same `count`, `is_simple`, `flags=1`, `stream_size=0`, `unk=0`, DDS
  data) - the **only** difference being native vs novel name hash.

---

## 4. Every approach tried, and why it failed

### a) Boot-overlay sync load (`[BootOverlay] Enabled=true`)
**Failed: deadlock.** Boot-phase load flushes synchronously at the boot barrier;
`state_splash.lua` also does its own sync flush -> collision/deadlock. Also
fundamentally, sync flush = infinite `WaitForSingleObject` (see #2).

### b) Load at main menu, async (`load_package(pkg, false)`)
**Failed: never completes.** The idle main menu doesn't pump background streaming;
loaded bytes freeze partway (native packages froze too - the menu test was
confounded). Confirmed via instrumentation: `loaded < size`, never onlines.

### c) Load at main menu, sync flush (`load_package(pkg, true)`) - the "ham recipe"
**Partial.** ham (1 tiny texture, native hash) onlines. The crane **hangs**: sync
flush busy-waits `WaitForSingleObject(INFINITE)` for a completion the novel
texture/material never posts -> hard hang, no crash, no log.

### d) Load during the level LOAD SCREEN (`StateLoadGame.on_enter`, async)
**Failed: never completes.** Instrumented result: `loaded=273294 / 273294,
online=false, loading=true` for 900+ frames. The file reads **fully** but the
per-resource bring-in never completes. Rules out: streaming pump, shader context,
multi-chunk - all present here, still stalls.

### e) Deferred load (wait for `are_all_packages_online(COMMON+AVATAR)` then load)
**Failed: crash then stall.** Concurrent load initially crashed (that was the bad
dependency, #4g). After fixing, still stalls like (d).

### f) Bundle structure fixes (dependency + alignment)
- **Bad package dependency:** the package resource listed the material's dep as a
  garbage hash (`0xe9a7453f9fcb18cc`, hand-copied) -> native segfault on bundle
  parse. **Fixed** by matching native convention: materials declare `depcount=0`
  (verified across 81 native bundles). Removed the crash, not the stall.
- **Alignment padding:** we had inserted 4-byte padding between resources; native
  bundles do not. **Fixed** (pack consecutively). Did **not** fix the stall - the
  texture-only bundle was already structurally identical to ham.

### g) Wrong-field / hook wiring bugs (fixed, not root causes)
- `Mods.hook:set("Game.update", ...)` at mod-load time -> `could not resolve target`
  because `Game` doesn't exist yet. Must hook `require` first, then install
  `Game.update`/`ScreenMainMenu.update`/`StateLoadGame.on_enter` once their chunk
  has run (the pattern every other mod uses).
- Inline `open(ini,"w").write(open(ini).read()...)` truncated `bundle.ini` to empty
  (loader then skips the bundle). `manifest.json` is load-bearing: the C++ loader
  skips a bundle if `manifest.json.resource_count` / `package_path` disagree with
  `bundle.ini`.

### h) HD2-style injection into a native bundle (`food_units`)
The community model (HD2 patches the base archive; VMB-compiled mod bundles are
loaded through the indexing path). We appended our unit+texture+material into
`resource_packages/food_units` (a `COMMON_GAME_PACKAGE` loaded every boot),
bumped its TOC count 50->53.
- **All three resources:** native **crash** during bring-in (material/unit).
- **Texture only (50->51):** **no crash, but the game HANGS.** food_units now
  contains our novel texture, which never completes -> food_units never onlines ->
  the boot sequence waits on `are_all_packages_online(COMMON)` **forever**.
- **Conclusion:** being inside an indexed, engine-loaded, at-boot native bundle
  does **not** make a novel-hash texture complete. **Placement is not the problem.**
  This is the strongest evidence that the blocker is render-side completion tied to
  the hash, not bundle registration/indexing.

---

## 5. What the same-engine communities do (VMF / Helldivers 2)

- **Vermintide (VMB/VMF):** custom textures load because the **Vermintide Mod
  Builder runs the real Stingray data compiler** and the bundle is loaded through
  the game's mod path that indexes new resources. For materials they **don't author
  custom ones** - **Material-Hijack** hooks unit spawns and calls
  **`Material.set_texture()` at runtime** on the instance, reusing an in-game
  material. (github.com/dalokraff/Material-Hijack)
- **Helldivers 2:** modders **patch the base archive** (`....patch_N` +
  `.gpu_resources` + `.stream`); GPU/texture data lives in the separate
  `.gpu_resources` section. New resources are added *into* the indexed archive set.
- **Takeaway:** neither community hand-rolls a standalone novel GPU resource and
  expects it to complete. They either (a) run the SDK compiler, or (b) reuse a
  native material and swap texture data at runtime, or (c) patch the base archive
  with a proper GPU-resource section.

---

## 6. Leading hypothesis for the wall

Novel-hash **GPU resources** (textures, materials) never post their opcode-1
completion because the render device only has resource slots for hashes present
when its resource database was built (base-game data at boot). A runtime-added
novel hash has no render slot, so the GPU bring-in never finalizes -> no completion
-> `has_loaded` false -> stall (or hang if something waits on it). Units are CPU-only
and don't need this. Native-hash overrides reuse the existing slot.

**Not yet found:** the code that *inserts* into the render-side slot table, i.e.
how a native texture's slot is created at boot. Patching that for our hashes is the
untried "proper" fix but requires more RE (the insert side of `[loader+0x48]` and
the RenderDevice per-type resource arrays).

---

## 7. Viable directions (not yet done)

1. **Render-slot RE:** find where native textures get their render-side
   registration at boot and replicate it for our hashes (deepest, most general).
2. **SDK-equivalent compilation:** produce a properly *compiled* Stingray texture
   resource (the `.gpu_resources`/stream split HD2 uses) rather than inline raw DDS.
3. **Material-Hijack style, but the texture problem remains:** a runtime
   `Material.set_texture` needs the custom texture *loaded*, which is the exact thing
   that stalls. Only viable once a novel texture can complete.
4. **Pragmatic fallback (works today):** ship the custom crane **unit** (loads
   fine) and give it a **native** material; put the checker into a **native texture
   hash** via `replace_textures_v4` (in-place). This renders but *does* override one
   native texture - contrary to the "no override" goal.

---

## 8. Key files / addresses

- Bundle tooling: `replace_textures_v4.py` (authoritative parser/compressor),
  `bundle_tools.py`, `add_bundle_to_db.py`.
- Crane assets: the crane test mod (unit `Medieval_Crane.unit`, `build/checker_diff.dds`,
  `build/m_crane_custom.material`).
- Loader: the loader's `bundle_manager.cpp` (manifest validation, DB patch,
  contents/ copy).
- exe: flush `0x6381f0`, has_loaded `0x638240`, per-resource wait `0x6361f0`,
  process-one `0x635f80`, availability `0x635e80`->`0x632730` (`[loader+0x48]`),
  package load `0x638270`->`0x637aa0`, worker `0x632480`/`0x633100`/`0x632a70`.
- Native texture hashes proven to work: `gameobjects/food/ham_diff`
  `0xdca96153a4ee0ccf`. food_units bundle `cd241d5192024482` (50 resources).

---

## 9. Leading hypothesis REVISED (2026-07-05): the wall is the MIP CHAIN, not the hash

Fresh RE + byte-level comparison suggests the "novel-hash GPU resources have no render
slot" theory (#6) is probably **wrong**, and the real blocker is that our custom
texture ships **only 1 mip level** while the engine expects/brings-in a full chain.

### Evidence
- **Byte diff (both decompressed, raw DDS at `offset+36` - wrapper format identical):**
  our checker = **128x128 DXT5, `mipMapCount=1`**; native ham = 256x256, `mipMapCount=9`.
  Our DDS sets the `DDSD_MIPMAPCOUNT` flag (`0xA1007`) but provides only the top mip.
- **0 of 23** native food_units textures are 1-mip. Every one carries the full chain
  (`mips = floor(log2(max(w,h)))+1`); even a 4x4 has 3 mips, a 128x128 has 8.
- **"Native override works" is confounded.** `replace_textures_v4.convert_to_dxt5`
  forces `orig_header.mip_count`, so *every* successful override already had a full
  chain. Novel-vs-native hash was never isolated from full-chain-vs-1-mip.
- **The #4h food_units hang refutes the registration/skip theory.** The load gate
  (`0x637aa0`) *skips* on an availability miss (release-stub log `0x4f9a60`) - a skip
  would let food_units online *without* the texture, i.e. **no hang**. It hung ->
  the texture **was queued and the worker never posted opcode-1 completion** -> a
  worker/bring-in (bytes) problem, which is where mip handling lives. Not a miss.
- Units (novel hash) complete because they're CPU-only - no mip bring-in. The novel
  hash is a red herring shared by the resources that *succeed*.

Plausible mechanism: texture bring-in signals completion per-mip (or sizes the read
from the full chain) and waits on mips that never arrive -> completion never posted ->
`has_loaded` false forever = the exact stall in #4c/#4d/#4h.

### Load-gate RE (new, verified)
- `0x638270` package.load -> iterates per-type resource **groups** `pkg[+0x40][i]`
  (`count pkg[+0x38]`); each group: `+0x30`=ResourceManager, `+0x34`=type,
  `+0x40`=res count, `+0x48`=entry array (stride `0x48`), `+0x50`=bypass ptr.
- `0x637aa0` per group: for each resource, if `grp[+0x50]==0` do avail-lookup
  `0x635e80`->`0x632730` (virtual, `[loader+0x48]` resource-DB); **miss -> skip+log**,
  **hit -> enqueue** `0x636480`. If `grp[+0x50]!=0`, enqueue unconditionally.
- `0x636480` looks up the **type handler** (`[loader+0x64]`, stride 0x80) and pushes
  the load request to the worker queue. So a resource that passes the gate *is* queued.
- Package-resource blob format (verified): `u32 entry_count` then
  `{ u64 type, u64 name, u32 dep_count[+deps] }` per entry, then trailing `u8` flag.
  **A package onlines only when every listed entry completes** - so a texture-only
  test MUST rebuild the package blob to list *only* the texture (else it waits on
  material/unit that aren't in the bundle - an independent hang).

### Fix applied + test staged
- Root defect in the crane mod's `build/checker_diff.dds`: built with `mip_count=1`.
- Generated `build/checker_diff_mips.dds` - 128x128 DXT5, **full 8-mip**
  magenta/cyan checker (byte-exact full-chain size, verified).
- Installed test bundle `mods/bundles/CraneTexTest/5bfdd50f98f5d0d9` was already a
  clean texture-only isolation (package lists exactly the 1 texture). Swapped its
  texture data 1-mip->8-mip in place (backups: `*.pre_mipfix`), manifest size->22000.
- **To test:** `mv bundle.ini.disabled bundle.ini`, launch, trigger the crane_test
  load (menu sync-flush path, #4c). Onlines => mips were the wall => regenerate unit
  textures + material with full chains. Still hangs => build control (novel name +
  ham's exact 9-mip body) to finally pin hash-vs-bytes before any render-slot RE.

**[POSTSCRIPT: the 8-mip checker still hung - mips alone were NOT the fix. The
control test (ham's body under our novel hash) ONLINED, disproving the novel-hash
theory and proving the wall was our texture bytes. The missing piece was the
4-byte trailer - see #10.]**

---

## 10. * THE COMPLETE WORKING RECIPE (2026-07-05, all confirmed in-game) *

End state achieved: `resource_packages/custom/crane_a` (package + custom unit +
custom texture) and `resource_packages/custom/crane_b` (package + custom material)
both online; `spawn_unit("units/custom/crane_test/crane")` renders the crane with
the magenta/cyan checker via the custom material. No native asset overridden.

### 10.1 Texture resource format (root cause #1: the 4-byte trailer)

A compiled Stingray texture resource (bundle `data` field, `stream_size=0`) is:

```
[128-byte DDS header][full mip chain, top mip -> 1x1][4-byte trailer]
```

- **The 4-byte trailer is MANDATORY.** All 23 food_units textures have exactly
  +4 bytes after the computed mip chain (values seen: `00000000`, `4a07531f`,
  `be0fc23f` - `00000000` works). Without it the loader worker never posts the
  opcode-1 completion -> `has_loaded` stays false -> package never onlines, and a
  flush/level-load waiting on it hangs. **This was "the wall" all along.**
- DDS header must match native conventions: flags `0x000A1007`
  (CAPS|HEIGHT|WIDTH|PIXELFORMAT|MIPMAPCOUNT|LINEARSIZE), caps1 `0x401008`
  (COMPLEX|MIPMAP|TEXTURE), pitchLinear = top-mip linear size, pf_flags `0x4`
  (FOURCC), fourcc DXT1/DXT5/ATI2.
- **Full mip chain required by convention**: every native texture has
  `mips = floor(log2(max(w,h)))+1`. (A 1-mip texture also hangs; 8-mip without
  the trailer still hangs - the trailer is the decisive part, ship both.)
- Native textures carry an NVTT signature in the DDS reserved area
  (`[60:64]='UVER'`, `[68:72]='NVTT'`, `[72:76]=00010200` = v2.1.0). Not
  sufficient by itself; include it to stay native-identical.
- Our hand-rolled DXT1 encoder's pixel data is accepted fine (checker renders).

### 10.2 Unit resource format (root cause #2: trailing sections)

A native `.unit` is `[mesh section][trailing sections ~2KB][32-byte footer]`:

- Mesh section (what `gltf_to_unit.py` produces): sig `0x00010090`, mesh count,
  vertex buffer, elements, index buffer, shapes, bbox, then
  `material_count x {u32 len, name string}` - the strings are **slot labels
  only** (natives use short names like `m_ham`).
- Trailing sections (what our builder omitted): collision/physics actors
  (`a_collision`), FlowCallbacks data, sub-resource hash refs
  (`{u64 hash, ffffffff}`...). **A unit without these loads (bring-in is a CPU
  copy) but CRASHES natively at the later resolve/patch stage.**
- **Footer (last 32 bytes): `04000000` + 12 zero bytes + `u64 material_resource
  name-hash` + 8 zero bytes.** This hash IS the material binding (root cause #3):
  patch `unit[len-16:len-8]` to bind a different material. Every native unit ends
  in zeros - a unit ending mid-string is malformed.

**Working build path:** `glb_to_template_unit.py <native_template.unit>
<mesh.glb> <out.unit> [scale] [material_label]` - splices your geometry into a
native unit and preserves the template's trailer verbatim; then patch the footer
hash to your material. Template used: ham_plate unit (`0x8aeed77b10003a6c`,
8660 B, trailer 2134 B) from food_units. Pick a template whose material/shader
matches your needs (its physics/collision come along for the ride).

### 10.3 Material resource (needed NO format fix)

- Our material was a byte-clone of the template unit's own native material
  (ham_plate's, 460 B, shader id `0xcf752a73093fc934` at offset 8) with the
  **diffuse texture slot hash at offset 276** remapped to the custom texture.
  Slots at 288 (normal) / 300 (spec) left pointing at native ham textures.
  It onlined unmodified - materials have no trailer quirk. Head format:
  `0a000000` + u32 count + u64 shader id + ...float params.
- Cloning the *template unit's own* material guarantees shader/vertex-format
  compatibility with the spliced mesh.
- **Naming convention:** native material resources are named by their unit's
  path (`gameobjects/food/ham_plate` names both the unit and its material).
  A custom path (`materials/m_crane_custom`) works fine - the binding is the
  unit footer hash, nothing parses the path.

### 10.4 Package + bundle structure

- Package resource blob: `u32 count` + count x `{u64 type_hash, u64 name_hash,
  u32 depcount=0}` + trailing byte `0x01`. Materials/textures/units all declare
  depcount=0 (natives do).
- Bundle: `u32 count`, 256-byte header region (zeros OK), TOC `countx{type,name}`,
  then resources back-to-back, each `{u64 type, u64 name, u32 flags=1,
  u64 stream_size=0, u32 main_size, u32 unk=0}` + data. NO alignment padding.
  Multi-chunk zlib, 64 KB uncompressed chunks. `replace_textures_v4.py`
  (`parse_bundle` / `rebuild_simple_bundle` / `compress_bundle`) is the
  authoritative tooling.
- Install: `mods/bundles/<Mod>/{<hash>, <hash>.stream (empty ok), bundle.ini,
  manifest.json}` where `<hash>` = murmur64A(package path). bundle.ini
  ResourceCount and manifest resource_count/package_path MUST agree or the C++
  loader skips the bundle. Loader copies to `contents/<hash>` at boot.
- A package onlines only when EVERY resource in its blob completes - keep test
  packages minimal to isolate failures.

### 10.5 Loading method

- **Always async** (`Game:load_package(path, false)`). flush=true blocks the
  main thread on a worker completion (`WaitForSingleObject INFINITE`) - any
  problem = permanent freeze (#4c).
- Load screen (`StateLoadGame`) pumps the streamer and is the natural place
  (hook `on_enter`, poll in `pre_update` - install hooks via a `require` hook,
  and use `rawget(_G,"StateLoadGame")`: strict.lua throws on undeclared reads).
  **In-gameplay async loading also completes fine** (`Game.update` pumps
  `package_manager:update()` every frame - the crane_b material was loaded
  mid-gameplay). The idle MAIN MENU does not pump (#4b) - avoid it.
- `Game:is_package_online(path)` nil = never requested, false = loading,
  true = online. Spawn only when online.

### 10.6 Why every earlier theory was wrong (for posterity)

- **"Novel hashes have no render slot" (#6): WRONG.** Ham's exact texture bytes
  under a novel hash onlined instantly. Nothing needs registering at boot.
- **"Mip count was the wall" (#9): PARTIAL.** Full chain is the native norm, but
  the 8-mip checker still hung without the trailer.
- **"Placement/indexing matters" (#4h): WRONG-ISH.** The food_units injection
  hung because the injected texture lacked the trailer, not because of placement.
- **The great confound:** overriding a NATIVE hash "works" because the engine
  reuses the already-resident boot copy - your bytes never go through bring-in.
  So byte-level format bugs stayed invisible until a truly novel resource forced
  a real bring-in. (Also why the magenta ham override "onlined but didn't change
  appearance".)
- Debugging method that finally cracked it: **swap known-good native bytes under
  the novel name (isolates name vs bytes), then binary-search the byte diff**
  (header vs pixels vs trailer). And byte-diff EVERYTHING against natives:
  all three root causes were visible as plain byte differences.

### 10.7 Current live artifacts

- `mods/bundles/CraneA/d9341afba97a8158` - pkg `resource_packages/custom/crane_a`
  + unit `units/custom/crane_test/crane` (`0x825f664e8e6c7eb8`, template-spliced,
  footer->`0xda9a7e147dbaa1e0`) + texture `custom/crane_test/crane_diff`
  (`0x9fcb18ccc16a2347`, 256x256 DXT1 9-mip checker + trailer).
- `mods/bundles/CraneB/e9cfd890c6f1a023` - pkg `resource_packages/custom/crane_b`
  + material `materials/m_crane_custom` (`0xda9a7e147dbaa1e0`, ham_plate clone,
  diffuse->checker).
- Loader Lua: `mods/functions/RuntimeTexLoad/script_main.lua` (loads A on load
  screen, B sequenced after) + Duckmode `test any` (self-issues B if missing,
  spawns the crane when both online).
- Backups of every intermediate bundle state: `*.pre_mipfix`, `*.mipfix`,
  `*.texonly`, `*.allslots`, `*.scratchunit`, `*.hammat` in the bundle dirs.
- Next consolidation step (untested): merge into ONE 4-resource bundle now that
  every resource type is proven.

## 11. WHERE WE ARE (2026-11-01): the quilt piece, working, and what each part is

This is the state the build is in after the `duckomp_room` quilt work. Everything below was confirmed
in-game by the author unless it says otherwise. The long-form day-by-day record is `FINDINGS.txt`
9H.99-9H.113; this section is the summary you want to read first.

### 11.1 What ships

`scripts/build_level_mod.py scripts/arena_mod/quilt_test_mod.json --export` takes the author's
`.blend` to a deployed, verified bundle in one command:

    export  -> blender_export_glb.py        (realise instances, bake mirrors, per-LIB_ units)
    units   -> build_own_units.py           (one splice per kind, on a native template)
    level   -> level_from_glb.py --scratch  (our entity table, no donor)
    package -> mod_bundle_builder.py --flat
    verify  -> check_deployed_bundle.py     (manifest AND every unit's trailer)

Current `CustomRunLevel` at `mods/bundles/`: **45 resources = 1 package + 1 level module + 2 textures +
1 material + 40 units**, 169 placements -> 171 level records. `check_deployed_bundle.py` prints "every
unit agrees with the native template whose trailer it wears".

Materials in the level: **112 placements of our wood** (`0xa7303f91a211e285`), **14 of the game's own
water** (`0x24e90bd10dfcaf16`), and **43 native placements keep theirs** (`0x71a5f63129626987`).

### 11.2 The rules that turned magenta into wood (9H.106)

The material resolver is a CLOSED DATA LOOP: unit mesh-block string -> thin hash -> the material that
REGISTERS that same thin -> that material's texture slots. A custom material only resolves if every link
is novel and every texture slot points at a texture that ships:

- novel hashes at every level (unit, material, texture, and the swatch name the mesh block stores);
- the material registers the unit's swatch thin - not just any thin;
- the material's shader must be resident in the module (ours is cloned from `caves_dragon_bones`,
  shader `0x708cf770093fc934`);
- every texture slot points at a shipped texture (a normal map needs the ATI2/BC5 header below).

A kind that keeps a NATIVE look needs THREE settings, and missing any one fails differently:

    unit_materials[path]      = <native material>   footer          absent -> renders OUR material
    footer_exclude           += [slug]              stamp guard     absent -> the global stamp eats it
    unit_mesh_material[path]  = <swatch name>       mesh block      absent -> material bound, swatch missed

**MAGENTA = the MATERIAL was not found. A MISSING TEXTURE = the material was found, its SWATCH was not.**
That distinction is what identified the water (9H.111).

Textures are written by `resource_tools/texture_tools.py` with an NVIDIA-native DDS header: `UVER`@0x3c,
`NVTT`@0x44, `0x00020100`@0x48, and `DDPF_NORMAL 0x80000004` + `A2XY`@0x58 for ATI2/BC5 normal maps.

### 11.3 Mirrors: bake the reflection, never carry a negative scale

A level record can hold a negative scale and the geometry lands correctly - but the reflection reverses
triangle winding and this renderer does not compensate, so the mirrored side's faces are culled. So the
exporter bakes the reflection into a private mesh and flips its normals, then places it at `A = M @ S`
(with `S` the reflection): `A @ S = M`, so the geometry still lands exactly where Blender has it, while
the record keeps a positive scale. One reflected variant per MODEL (30 variants, not one per instance).
An X+Y mirror is a rotation (determinant +1), so it needs no variant at all.

### 11.4 Collision is the TEMPLATE'S TRAILER, and bounding boxes work

A mesh carries no collision. Every unit wears the physics blob of the native template it was spliced
into, and the build reads that blob back out of the file it just wrote:

    caves floor  0xea19fa9b9a9dc86a   108 B, nav 'floor',   3 sub-shapes   <- all 40 of our units
    caves pillar 0xf8d74c42991589b7   220 B, nav 'blocker', 7 sub-shapes

Role selection is `name flag (_walkable/_collision) -> build.physics[base] -> 'none'`, and `'none'` maps
to the FLOOR template. **TRIED AND REVERTED (9H.112):** pointing the 24 plank bases at `'collision'` did
give them the 220 B blocker, and it "ruined all of the collision". `none -> floor` is the working state -
do not swap a quilt kind onto the pillar template. What makes the author's own planks collide in the
asset they came from is therefore NOT the unit role, and it is not the mesh either (measured:
`LIB_Plank` carries no properties, modifiers, children, vertex groups or collider objects at all).

**The trailer map itself was corrected on 2026-11-02 (FINDINGS 9H.114).**  It is a sequence of
sections, and the physics byte array is the SECOND one: its size is at trailer+4 and its bytes start at
**trailer+8**, not +16.  The 32-bit keys inside compiled data are `murmur64(name) >> 32`, which names
the collision directly - the 8x8 floor templates carry `static` + `default` + `floor`; the pillar
carries `static` + `stone` + `wall`.  The measured collider law is still

    half_extents = COMPILED_HULL_extents / 2 * placement_scale + 0.025

and the hull is not always the render mesh: it equals it for the 8x8 floor (4.025, 4.025, 0.025,
exact) but is compressed for the pillar (0.679 x 0.760 x 2.92 at scale 1 vs mesh 1.01 x 1.09 x 3.02).
Use `scripts/unit_physics.py <unit>` to see a trailer's blob, actor table and named hashes before
choosing a template or writing a collider.

**CONFIRMED IN GAME 2026-11-02; `_cbb` RULE 2026-11-03.**  The bbox route is working.  Since the
2026-11-03 author convention, **only a master marked `_cbb` gets a bounding box**; the marker is
stripped from the unit path and covers the numbered/mirrored/`_inst`/bake variants, and a
`collision_boxes` entry for an unmarked kind is ignored.  The 2026-11-03 quilt build boxed **52
kinds / 166 placements** (24 planks + 4 wood supports on the floor patch, `"z": "top"`; 24 standing
planks on `crypt_wall_2c`, `0x049c1255ed663e67`, a 4 x 1.16 x 6.00 vertical wall, via
`templates_by_kind`); its level places 363 units.  The author reports the planks walkable, the wood
supports colliding and the standing planks colliding; that confirmation is from 2026-11-02, and the
big 2026-11-03 scene is built/deployed but not separately reported.  **As of 9H.121 unmarked generated
props use a native 0-byte physics template and are non-colliding; `Double Chain` and
`Double Chain_mirror` read back `physics 0 B`.  Explicit floor/terrain units keep their walkable
templates, and marked `_cbb` families use the centered 248 B box.**  The cave torches are native as
of 9H.116 and are not built or shipped.  The
full recipe is `model_tests/LEVEL_GLB_WORKFLOW.md` section 10 and FINDINGS 9H.114/9H.115.  This is
still a **box** route; authored collision geometry (`_fc`) remains the compiled-hull writer.  As of
9H.120 the quilt no longer shifts the mesh onto the template box; the unit keeps its GLB origin and
the level uses the instance transform directly.  See §11.7.

**RUNTIME ROUTE (2026-11-03, 9H.132).**  The template/bbox route above is no longer the only
route: `scripts/collision_map.py` splits `_walkable` meshes into 4-vertex planes and turns
`_cbb` objects into their own bboxes, and `CollisionAuthoring` spawns the result with
`PhysicsWorld.spawn_box`.  It needs no unit, blob, record-scale multiplier or material.  The
quilt config ships it OFF (`build.collision.mode: none`) because the current level uses the
NAV proxies; enabling it means disabling `build.nav`.  Limits: `spawn_box` takes no rotation
(world AABB; 90-degree yaw exact, slopes/45-degree boxes marked `aabb_approx`), a trapezoid
needs `--slice N` and eventually the blob writer.  See `Data/COLLISION_AUTHORING_RESEARCH.md`
and FINDINGS 9H.132.



**9H.116 follow-up (2026-11-03).**  The chain now ships its own packed `2K Medieval Metal 1`
basecolor: `dump_textures.py` decides `LIB_` objects by the unit map (custom chain included, native
torch excluded), `build_materials.py` clones the native `props/d01_crypt/chains_var01` chain shader
per texture set and patches its diffuse hash, and the chain unit carries `m_chains` +
`materials/duckomp_chain`.  The cave torches are native `props/d01_caves/torch_fire_caveboss`
(`0xf2aa86687d20d49d`), 9 level records with **material 0** (the engine uses the torch's own
material), no shipped unit.  The quilt uses `cull_fill_x`: x 1.142456 fills the 64-unit four-cell length (the authored hall is
56 units), y 1.000000 (the cross-section is exactly 16), so the final content is 64.00 x 16.00 x
15.16.  The low wall row is inside the cell and both wall rows are native, including `_mirror_y`;
`cull_root_fill` (y 1.4190, a 42% cross-axis shear) is still retired.  See 9H.116-9H.120.

**9H.117 native game walls.**  The updated blend adds 11 `LIB_caverock_wall_*` masters and 21
instances.  They map natively to `blocks/d01_caves/walls/<base>` with no template; the build ships no
wall units/textures/materials, the level has 28 wall records at material 0 with the game colliders,
and the two placed kinds are `caverock_wall_4c` (14) and `caverock_wall_low_4c` (14).  The other nine
masters are palette orphans until copied into the piece.  The latest walls include the low row that sits 1.371 outside the cull box, so
`quilt.keep_outside` keeps those native copies and `fill_x` clamps y to 0.853740; the post-build
content is 64 x 16 with all 14 + 14 wall copies and all 184 chains (the clamp only ever shrinks; a
narrow piece keeps y 1.0).

### 11.5 Instancing: realise the scatter, and the scatter must pick

`blender_export_glb.py` unrealises/realises geometry-nodes instances so each becomes a placement of its
own model - the 2026-11-03 quilt export realises **125 instances**. A scatter whose
`Instance on Points` has `Pick Instance=True` with an unlinked `Instance Index` puts EVERY instance on
child 0; the author fixed that in the `.blend`, and the export now spreads across `LIB_caves_bone_02`
(22), `LIB_caves_bone_01` (14), the eleven planks (5-7 each), `Wood` (8) and `LIB_Topside` (5).
The ribcage is recognised as a native prop (`props/d01_caves/caves_bone_ribcage_01`, 7 placements, not
built and not shipped), as are the bones and the dragon jaw.

**Geometry-nodes `Array` (2026-11-03).**  The wall objects use a modifier named `Array` whose output
is `Instance on Points`.  `realize_instances()` used to copy the host with that modifier still on it;
each copy then emitted instances-only and the glTF exporter wrote it with **NO MESH**, so the level
skipped it.  A host copy now has the `GeometryNodeInstanceOnPoints` modifier removed and carries
`gauntlet_instance_content`; `level_from_glb.py` keeps marked copies instead of treating every
non-`LIB_` instance as a duplicate curve host.  The 28 wall records (14 full + 14 low) are those
array elements.

### 11.6 Open items

- **Mirror north-south offset - RESOLVED (9H.120).** The offset came from the collider-shift vector,
  not the GLB: `build_own_units.py` moved each mesh onto its template box and the level subtracted
  that vector through the record rotation/scale.  `normalize_unit_origins: true` removes the shift
  entirely; the level now copies the GLB instance transform relative to `LEVEL_ROOT`.  Every
  base/mirror plank visual centre in the final build is at y = 8.159.
- **Per-instance materials.** One swatch name is the lookup key, so a per-surface material means one
  novel swatch + material + footer per surface. Deferred.
- **Stale units.** `scripts/arena_mod/units/` keeps files from earlier naming (`ribcage_node58.unit`,
  418 KB, old jaw units). Verified NOT shipped (the bundle carries only what the manifest lists), but
  they clutter the deploy listing; a sweep before packaging would tidy it.
- **`MaterialProbe` is not viable (9H.94/9H.95).** Hooking the engine's material resolver `FUN_00670190`
  with MinHook crashes at startup - the trampoline cannot be built for a function that begins `83 ec 24`
  (a 3-byte instruction) and execution lands at `0x00C500C4`. The loader ships the probe DISABLED
  (`[MaterialProbe] Enabled=0`) and defaults to off. Do not enable it without verifying the trampoline.

### 11.7 Final placement model (2026-11-03): normalize the units, copy the instances

The author's rule: the `.blend -> .glb` stage owns the final instance map, with all modifiers applied
and transforms normalized from `LEVEL_ROOT`; the `.glb -> .level` stage places every instance exactly
where the GLB says, relative to that root.  Do not reconstruct offsets in the level.

    exporter : realises every array/mirror/scatter instance; each is a mesh node under the shared
               unit key.  A host copy is stripped of its instance-producing Nodes modifier and tagged
               `gauntlet_instance_content`.
    units    : `build.normalize_unit_origins: true` -> `build_own_units.py --no-collider-shift`.
               Shared .unit meshes keep the GLB object's own origin; `unit_offsets.json` is empty.
    level    : `level_from_glb.py` maps each final node to a unit and copies its root-relative
               transform.  No collider-offset subtraction, no quaternion-offset correction, no
               second pass after the grid.  `snap_level_to_grid` only applies the declared cell
               normalization about `LEVEL_ROOT`.
    result   : 400 records = 398 placements + 2 of ours; 364 custom, 36 native; 14 + 14 wall records;
               55 shared custom units; `fill_x` x 1.142456, y 1.0; content 64 x 16 x 15.36.
               `check_deployed_bundle.py` OK; planks base/mirror both centre at y = 8.159.

Collision note: the physics trailer is still the shared template's collider.  Its mesh is no longer
shifted onto the template box.  If a collider needs alignment, fix the unit/template origin pairing;
never reintroduce a rotated level-side offset vector.

### 11.8 Collision policy experiment (2026-11-03): REVERTED after spinning

The first attempt at "no collision by default + centered boxes" was **reverted**.  It caused the
author's "everything was spinning" report.

The mistake was the template identities, not the direct-placement path:

- `0x1b63bd09ba803c1a.unit` is **`lights/light`** - 0 B physics, but a light/flow unit.
- `0xfc2f67ef94fc1556.unit` is
  **`characters/orc_juggernaut/abilities/orc_juggernaut_thrown_weapon`** - an ability/thrown-weapon
  unit with a 248 B actor/flow trailer.  Putting that on the planks explains the spinning.

The known-good templates were restored and the bundle redeployed at 05:18:42.

Next test is deliberately one variable at a time:

1. Keep `templates.none` on the known-good floor template and switch only marked plank/support/
   standing kinds to `props/d01_caves/plank_thick` (`0x71a65a5ff7ddc7e9`; mesh 1, blob 80, centered
   bbox, `static/default/wall`, no ability flow).  If the spinning stops, the ability template was
   the sole cause.
2. Only then test one neutral no-physics candidate for `templates.none`.  **BOTH CANDIDATES IN THIS
   LIST WERE REJECTED LATER:** `pile_small` leaked pickup/gold flow (9H.130), and `weapon03` is
   skeletal - section-1 count 1 - and crashed the quilt at `0x28452E` (9H.131).  Do not use
   `lights/light`, `light_proxies`, `skydome`, `pile_small` or `weapon03` as generic templates.

The current deployed build uses a locally stripped floor template; see 11.10 and FINDINGS 9H.131.

### 11.9 NAV_ collision proxies (2026-11-03)

Author convention:

- `NAV_*` objects are collision/walking authoring, not visual content.
- `NAV_*_walkable` is a one-sided walkable surface.
- every other `NAV_*` object gets a collision hitbox fitted to its mesh.

`scripts/blender_nav_map.py` runs in Blender, evaluates the NAV meshes with modifiers, and writes
`build/nav_instances.json`:

- each polygon of a walkable NAV mesh becomes one native
  `gameobjects/level_editor/invisible_walkable` plane, scaled and rotated to that polygon;
- each connected component of any other NAV mesh becomes one native
  `gameobjects/level_editor/unwalkable` box, fitted to its world AABB.

The NAV meshes stay in the GLB as authoring geometry but are excluded from the visual unit map and
from the normal placement loop.  `build_level_mod.py` generates the map and passes `--nav-map` to
`level_from_glb.py`, which appends the native collision records.

The first NAV build produced **14 placements** (8 walkable planes, 6 blocker boxes), making the
level **414 records = 364 custom + 50 native**.  `check_deployed_bundle.py` passed.  The native
`invisible_walkable` uses `m_collision_area`; the native `unwalkable` mesh carries `lambert1`, so
verify that the blockers are visually hidden in game before adopting them permanently.

**RESOURCE-RESIDENCY FIX (9H.124).**  The first NAV build referenced the level-editor units by their
native paths; the quilt crashed on load with a read at 0x80, while other levels were unaffected.
The level-editor units are not guaranteed to be resident in the caves module.  The build now copies
the exact `invisible_walkable.unit` and `unwalkable.unit` bytes into our unit directory, adds them as
resources, and the NAV map references `units/custom/duckomp_room/nav_walkable` and `nav_blocker`.
The level references those collision units from our bundle, but **that still crashed** (9H.125):
resource presence was necessary, not sufficient.  The 414-record build had both NAV units with
mesh_count 1 and bundle verification OK (8,101,938 bytes, 05:56:38); the global footer-material
pass skipped the two NAV files, so `cmp` against the native units was byte-for-byte exact.

**EDITOR-ONLY UNIT CONTRACT (9H.125).**  The copied NAV resources still crashed.  The second
crash is `0xC0000005`, read at `0x34`, RVA `0x270266`, instruction `mov edx,[esi+0x34]` inside
`FUN_00670190`: the third argument, the per-unit **material manager**, is NULL.  `invisible_walkable`
and `unwalkable` are level-editor authoring units with `m_collision_area` / `lambert1`, not normal
renderable props; native levels do not place them as ordinary units.  Shipping their bytes fixes
resource lookup but not their loader contract.  The NAV block was removed and the last bootable
build deployed (400 records, 06:13:11).  For proxies, build **normal custom units** with a native
collision trailer (e.g. `caverock_floor_4c_4c` / `plank_thick`) and a resident material.  A true
triangle-mesh collider needs a blob writer/compiler: the collision body is a 24-byte preamble plus
a variable shape stream (28-byte records only for primitive templates), and complex blobs such as
`chest_locked` are not `24 + 28*count`.  The runtime Lua API exposes `spawn_box`, `spawn_sphere`
and `spawn_plane`, but no triangle-mesh spawn.

### 11.10 A real zero-collision template, and the 08:28 animation crash (2026-11-03, 9H.131)

The 08:28 quilt crashed on load at `0x28452E`, not at the editor-unit material fault:

    exception 0xC0000005 at 0068452e  RVA 0x0028452E
    access    read at 00000000
    #0  0068452e  push dword [esi]        <- esi = DAT_007b4e6c = NULL

The decompiled path is `FUN_0045ac30` -> `FUN_00428b90` -> `FUN_00685f40` -> constructor
`FUN_006844b0`.  `FUN_0045ac30` takes that branch only when `[unit_resource + 0x168] != 0`;
that is the skeleton/animation flag, and the constructor immediately dereferences
`DAT_007b4e6c`, the `"animation_blender"` singleton.  `equipment/elf/weapon03` has trailer
**section-1 count 1**, so it is skeletal.  `pile_small` is also section-1 = 1.  The 9H.130
neutral-template check only looked at the blob and the actor table, so it missed this.

A neutral no-collision template now needs all three:

- section-1 count 0 (static; no skeleton/animation),
- physics blob 0 B and actor table 0,
- no gameobject/flow behaviour (pickup, light, door, spawner, etc.).

`scripts/arena_mod/templates/nocollision.unit` is made from the static floor by the corrected
`build_own_units.py:strip_physics()`.  The old strip read the blob at `trailer+16` and an actor
count at `+12`; the verified layout is blob at `+8` and actor count at `+8+blob_size`.  It now
removes the whole blob (size -> 0, the state of the shipped zero-physics units), removes the
actor entries together with the count, and rewrites both the ASCII nav word and its thin hash to
`ignore`.  It refuses a section-1 != 0 template, and `load_template()` refuses one for every
custom unit, so this crash cannot return through a future template swap.

Deployed 09:05:01: 414 records (378 custom + 36 native), all 55 generated visual units read
section-1 0 / physics 0 B / actors 0 / nav `ignore`.  The only custom colliders are the two NAV
proxy placements (walkable 80 B / 2 shapes, blocker 108 B / 3 shapes); 36 native records keep
their native trailers.  Bundle 8,080,406 B, `check_deployed_bundle.py` OK.

