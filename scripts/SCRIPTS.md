# scripts/ - RE toolchain index

The Python RE toolchain. Files are imported as modules by their neighbours, so
they stay in a flat directory (the 7 files marked **lib** are imported by
others - don't move them without updating importers). `grep -rnE '^(from|import) <name>'
scripts/` is the authority on who imports what: `list_game_bundles.py` and
`bundle_tools.py` lead, with 16 and 15 importers.

Two things sit beside the flat files:

- `wwise-unpacker-revamped/` - **third-party, not ours, and not used**: a fork of the
  Wwise-Unpacker project (`bnkextr`/`ww2ogg`/`vgmstream`) for *other* games' `.bnk`/`.wem`
  files.  Gauntlet has no Wwise content at all (FINDINGS 9I correction), so nothing here
  reads anything we hold - see `wwise-unpacker-revamped/README-GAUNTLET.md`.
- `resource_tools/` - one module per resource type (`level_tools.py`, `unit_tools.py`,
  `mesh_tools.py`, `material_tools.py`, ...). Six neighbour tools import this package, so
  a resource format belongs in a module here rather than in a new top-level script.
- `plane_mod/`, `level_probe_mod/` - mod trees and the tool that builds one
  (`plane_mod/make_room_levels.py`). Their content (`.level`, `.unit`, `.glb`, `mod.json`)
  is built, game-derived and gitignored; only the `.py` is versioned.

**The other half of this index is [`../hashcracker/SCRIPTS.md`](../hashcracker/SCRIPTS.md)**
- the cracker engine, its vocabularies and the sweeps that drive them. Neither file is
complete on its own: this one covers the game-side toolchain, that one the name-recovery
side, and a few tools (the reference hunts, the resource probes) appear in both.

Read first: [`../Data/FINDINGS.txt`](../Data/FINDINGS.txt) (master format document; the
live sections are **9H.\*** - units, levels, colliders, mod bundles - and **6x.\*** - name
recovery, both still being added to) and [`../Data/DEP/`](../Data/DEP/).

## Name recovery (the pipeline that produced the overlays)

| script | purpose |
| --- | --- |
| `crack_resource_names.py` | The original brute-forcer: 8 generators (lua paths, exe/ini strings, dirxstemxsuffix...) -> `resource_name_overlay.json`. |
| `crack_bundle_names.py` | Same idea for *bundle* names -> `bundle_name_overlay.json`. |
| `build_hash_database.py` / `build_complete_hash_database.py` | Build `hash_database.json` (the 142k-entry name dictionary the catalogue resolves against). |
| `make_family_vocab.py` | Per-family token/dir vocabularies (used by the older sweeps). |
| `mine_localization.py` | Mines the localization bundle (English block) into a name dictionary. |
| `scan_binaries.py` | Path-like strings from the game's `binaries/*.exe|dll` -> `bin_strings.txt`. |
| `scan_bundle_strings.py` | Strings from bundle bodies -> `bundle_strings.txt`. `--grep` also reports *which* bundle and entry hash holds a string (how a cut name is told from a name live code still references). |
| `make_progress_report.py` | The overall progress view -> `../Data/bundle_manifest/08_progress.txt`: live coverage (headline, by type, by package), the recovery timeline from git, and pointers to everything else. `05_summary.txt` is catalogue-only and its `Unresolved` line is the static `hash_database.json` metric, not ours - the note in `08_progress.txt` reads that number out of the file so it cannot go stale. |
| `make_missing_report.py` | `../Data/bundle_manifest/11_missing_by_bundle.tsv` - the missing view **grouped**: one row per `(package, bundle, type)` with the missing-row count, the distinct-hash count, the bytes, and the hashes themselves (size-ordered) in the last column. The missing rule is the sweeps' own (catalogue `name` empty **and** the hash absent from `resource_name_overlay.json`), so its totals are exactly the score line's complement - 162 groups, 2,092 rows, 900 hashes at the time of writing, per type: texture 672/252, animation 539/303, shader_library 350/137, material 205/89, particles 159/76, shader 64/36, unit 48/39, timpani_bank 37/37, level 12/10, flow 4/1, package 2/2. `make_progress_report.py` calls `write_missing_by_bundle()`, so every progress run refreshes it next to `08_progress.txt` (`--stdout` prints instead). `--by-hash` writes the flat counterpart instead - `../Data/bundle_manifest/13_missing_by_hash.tsv`, two columns `hash<TAB>under`, sorted alphabetically by package and then by hash, one row per `(hash, package)` placement, so "I have a hash, where does it live" is a grep (and reading down the file is one bundle's work list at a time): a hash can be under several bundles (the three `core/rendering/*` shader libraries share most of their holes) and a hash listed twice inside one bundle appears once. 845 hashes across 1,805 placements in 49 packages at the time of writing. |
| `make_names_by_bundle.py` | `../Data/bundle_manifest/12_names_by_bundle.txt` - every name we hold **grouped by the bundle it ships in**, alphabetical inside each bundle, names only (no hashes): a `### <bundle>   <package>   (N names)` header then one name per line. 13,972 name-rows in 76 bundles, which is more than the 6,932 distinct names because duplicated resources appear under each bundle that carries them - that duplication is the point of the view. `make_progress_report.py` calls it, so it refreshes with 08/11. |
| `reachability_audit.py` | Walks every bundle body, records which resources reference which (8-byte-aligned catalogue hashes), and reports per unresolved hash how many **named** resources point at it -> `../Data/bundle_manifest/09_reachability.tsv`. 1,044 of the 1,096 are referenced; 52 are orphaned (FINDINGS 60.14). |
| `hunt_shader_subsets.py` | Shader chains scoped by body size: each technique has its own size band and, within a technique, size predicts the flag count (`base` 1 flag ~ 68.6 KB ... 9 flags ~ 131.4 KB), so the sorted-subset enumeration is bounded. Pair it with the `shader_pass_flags` mined out of `render_config` (FINDINGS 60.14). |
| `extract_anim_refs.py` | Maps unresolved animation resources to their owning unit via `state_machine` bodies. |
| `catalog_bundles.py`, `add_bundle_to_db.py`, `bundle_database_manager.py` | Bundle catalogue + `bundle_database.data` bookkeeping. |
| `render_config_tools.py` | `render_config` resource handling. |
| `crack_by_rule.py` | Guess names by **rule** rather than vocabulary: the grammar of a name is derived and then walked, instead of crossing mined words. |
| `crack_siblings.py` | Crack unnamed resources by mutating the names of their **siblings** (same directory / same family). |
| `crack_from_hints.py` | All ways to cut a word run into vocabulary words joined by underscores. |
| `crack_from_referrers.py` | Name an unknown from its **referrers**, by swapping one token of the referrer's own name. |
| `crack_units_by_body_strings.py` | Join unknown **units** to named ones by the material / mesh names inside their bodies. |
| `crack_m_namespace.py` | The `m_` namespace, harvested from unit bodies, as candidate resource names (Stingray's material form). |
| `mine_glb_names.py` | Names from the JSON chunk of a `.glb` - the export corpus as a name source. |
| `hunt_loc_vocab.py` | Every plausible `snake_case` reading of a display string (the localization half of the vocabulary). |

## Cross-build hunting (deprecated and renamed content)

| script | purpose |
| --- | --- |
| `hunt_old_names.py` | Mines a snapshot's own harvested strings against that snapshot's *own* resource hashes (2014: 2,785 names, 2015-01: 3,102). |
| `hunt_build_diff.py` | Diffs one bundle between two snapshots and pairs resources whose **bytes are identical while their hashes differ** - a rename (341 moves 2015-01->2015-08). `--report-changed` also lists the opposite case: same name hash, different bytes, i.e. an asset that was reworked in place (4,298 between 2014-10-10 and 2015-08-11). |
| `check_build_liveness.py` | **Was this name ever a live resource, and in which build?** Walks each snapshot's real entries and tests a name's hash against them, plus the shipped catalogue's status. |
| `tools/apply_renames.py` (hashcracker) | Joins the two above: old name -> new name, and a token-translation pass over the old corpus. |
| `hunt_ref_graph.py` | The reference graph between ***resolved*** resources (FINDINGS #49) - who points at whom, which is what makes a referrer-based guess possible at all. |
| `hunt_texture_refs.py` | Prints `<referrer> -> [referenced names]` for resolved pairs, to learn the naming. Also indexed in [`../hashcracker/SCRIPTS.md`](../hashcracker/SCRIPTS.md) - it was written for texture recovery. |
| `hunt_level_refs.py` | For an unnamed resource, the resolved names whose **body size** is closest to it - the level / quilt side of the referrer idea. |

A harvest (`_names.txt`) is evidence of a *string*, never of a live resource, so it
always needs `check_build_liveness.py` (or `hunt_old_names.py`) behind it. Keep a
control name in every batch: `characters/gator_brute/gator_brute` should read live in
2014 and 2015-01 and absent in 2015-08.

## Runtime name capture

| script | purpose |
| --- | --- |
| `hunt_runtime_names.py` | Turns a `runtime_names.tsv` capture from the loader's name mining into three classes - **KNOWN** (the hash is a row we had already named: the control that proves the capture-and-hash chain end to end), **RECOVERED** (a previously unresolved row, now named by the engine itself) and **NEW** (no catalogue row at all). Reads the catalogue and `10_unresolved_master.tsv` read-only and writes its report *next to the capture*, so a session can be gone over before anything is folded into the overlay. `--list known|recovered|new`, `--out`. |

A runtime capture is a TSV of hash/name pairs produced by the C++ loader's name
mining; `hunt_runtime_names.py` reads one and classifies it. The engine's string
hasher for this build is at RVA `0xBCD0` (`HashNameAbi=3`) - see FINDINGS 60.15
for how it was located.


## Bundle inspection / analysis

`analyze_bundle.py`, `analyze_bundles.py`, `analyze_bundle_db.py`,
`analyze_bundle_structure.py`, `analyze_stream.py`, `analyze_database.py`,
`analyze_52byte_mat.py`, `analyze_material_format.py`, `analyze_mesh.py`,
`analyze_package_dependencies.py`, `analyze_real_material.py`,
`analyze_real_package.py`, `analyze_unit_bytes.py`, `inspect_bundle.py`,
`inspect_bundle_diag.py`, `inspect_material_layout.py`, `debug_bundle.py`,
`diagnose_texture.py`, `check_bundle_db.py`, `check_db_format.py`,
`check_hashes.py`, `check_dds.py`, `list_textures.py`, `find_material_names.py`,
and the scratch `_check_db.py`, `_check_entry_table.py`, `_compare_db.py`,
`_deep_compare.py`.

## Dumping the whole game

| script | purpose |
| --- | --- |
| `export_all_resources.py` | Walks every bundle and writes each resource body to a file named after it, with the type name as its extension (`named/<resource path>.unit`, `named/lua/managers/x.lua`, ...). Rows we could not name go to `unresolved/<type>/<hash>.<ext>`, one file per distinct hash - the gaps, kept visible. Also writes `index.tsv` (every catalogue row: status, type, name, hash, package, size, bundle, index, path) and `summary.txt`. `--dds-view` adds `view/dds/**`, a hardlink per texture whose body really is a DDS, so image viewers open them at no disk cost. `--convert` then runs `convert_export.py` in the same command, so the dump also grows the openable `view/` trees. `--only TYPE`, `--limit N`, `--named-only`, `--view-only`, `--jobs N`. |
| `export_timpani_audio.py` | Dumps **every sound in every `.timpani_bank`** to MP3 inside the export: `view/mp3/timpani/<resource path>/<NNN>[_<id>].mp3`, unnamed banks under `_unresolved/<hash>/`, plus `_manifest.tsv` with each sound's section, id, codec, channels, rate, frames, duration, bank offset, size, mp3 path, bytes and whether it was truncated/stitched. Vorbis goes to ffmpeg as an Ogg stream on stdin, PCM as raw samples chosen from the WAVEFORMATEX; one ffmpeg per sound, `--jobs` at a time, resumable, `--dedupe` collapses the repeated sections. A sound longer than 32 KiB ships as a 32,768-byte head, and the tail is stitched back from `<bundle>.stream` by bitserial + page sequence (FINDINGS 71.5). `--only NAME`, `--limit N`, `--q A`, `--no-stitch`, `--force`. |
| `convert_export.py` | Turns the dump into types you can just open: `view/png/**` (a `.texture` body is a DDS blob), `view/mp3/**` (`.ugg` is 16 bytes then an Ogg stream, through ffmpeg), `view/glb/**` (`.unit` -> glTF, using its companion `.bones` when it has one) and `view/level/**` (`.level` -> glTF, via `level_to_glb.py`: the scene is composed by walking the level's placed sub-levels - a room level is only its decoration layer and places its shell as `..._template` plus door-wall prefabs, so merging them turns a scatter of props into the full dungeon - editor/logic units such as the ~16,000-unit skydome are dropped, and the record's region-box field is not applied as a scale; see `--max-depth` / `--include-helpers` / `--apply-scale` on that tool). Unnamed rows land under `view/<kind>/_unresolved/`. The output extension is the kind's own, so `level` writes `.glb` too. Failures are counted, not fatal - cubemaps and BC6/BC7 defeat Pillow. A unit with `mesh_count == 0` (the logic-only `player`, blood decals, `carry_lights`, `ceiling_collisionbox`) is counted as **skipped**, not failed: there is no geometry to write. Each job gets its **own** temp file: `named/elias/*/audio/` is full of identical stems (`1_0_1.ugg`, `completed.ugg`, ...) and a stem-keyed temp path let parallel workers clobber and unlink each other's stream, which silently lost 10 of the 144 tracks on a clean rebuild. |

What the dump actually contains, learned the hard way: `.texture` bodies begin with
`DDS `, so they are real DDS files; `.lua` bodies are **LuaJIT bytecode** behind a
12-byte resource header, not source (the chunk name is embedded, which is why the
runtime capture named Lua so well); `.shader_library` names carry the chain form
(`base:...:diffuse_map:normal_map:static_lighting`); only 40 catalogue rows have a
`.stream` sidecar, so the dump is otherwise self-contained. 8,891 of the 17,880 named
rows are distinct resources - the rest are the same resource shipped in more than one
package - and the 2,124 unnamed rows are 915 distinct hashes, kept as 999 files (one
per (type, hash) pair).


## Extraction / decoding

`extract_all_textures.py`, `extract_textures.py`, `extract_textures_named.py`,
`extract_materials.py`, `extract_resource_samples.py`, `decode_materials.py`,
`decode_pkg.py`, `batch_export_glb.py`, `gauntlet_unit_parser.py`,
`level_to_glb.py`, `compare_runtime_units.py`.

`level_to_glb.py` exports a whole `.level` to one `.glb`: it decodes the 72-byte
entity table, resolves each entity's template hash to a `.unit`, builds each
unique unit's mesh once, then drops one glTF node per placed entity carrying its
position/rotation (FINDINGS 9H.2 and 9H.6).  Single file, a directory, or
`--export <root>` (every `named/**/*.level`); `selftest` checks the 371-entity
crypt room.

The rotation decode is **settled against the code and the running engine** (FINDINGS
9H.34, layout corrected in 9H.36).  A unit's transform is 48 bytes inside its 72-byte
record: the position is at record+0x30, the rotation is **four consecutive floats at
60/64/68/72** - so the quaternion's `w` is the NEXT record's offset-0 float, and the
scale is that record's offset-4 fields - and the engine normalises all four
(`k = 2/|q|^2`, FUN_0042d7f0, reached from FUN_00430440's per-unit walk at
`data + 0xb0 + i*0x48`).  A record's OWN offsets 0 and 4 therefore hold the PREVIOUS
unit's `w` and scale, which is what every earlier reading got wrong: the round trips
stayed byte-exact and the ids, names and positions all matched, while every rotated
placement was built from its successor's `w`.  The last unit's `w`/scale live in the
24 bytes reserved after the table (`u32[3] = table_end + 24`).  The old reading
("`w = -sqrt(1 - |v|^2)` reconstructed, offset 0 not a component") reproduced the
engine's `crypt_wall_4c` orientations only because a wall's yaw survives it; it was
wrong about the angle and invisible on identity placements.  `--pivot`,
`--rotation-snap`, `--yaw-scale`, `--yaw-offset`, `--swap-zw` and `--apply-scale`
remain **diagnostic only**.

The captures themselves are versioned in `Data/runtime_units/` - one JSON per level,
27 shipped levels / 67,682 units, straight from the engine, nothing recomputed, plus
`modules_d01_hub_room_custom_duckomp_room.json` (our own arena, captured after the 9H.36
fix, which reports the authored quaternions exactly). That is the
manifest; the combined `runtime_units.tsv` has the same fields per unit but merges
levels by the engine's index.

`compare_runtime_units.py <level> <runtime_units.tsv>` joins the engine's runtime
units to a `.level`'s 72-byte records.  The join key is the **template hash**: 
`Unit.debug_name(unit)` returns the unit's resource-name hash, which is the value
at record offset 32.  It prints the worst position disagreement and, when the
capture carries rotations, the engine's rotation beside each record's fields -
that comparison is what settled 9H.6.

`compare_level_capture.py <level file> <capture json>` is the same comparison for a
level of OUR OWN, where the hash join drifts (24 distinct kinds, and the engine's unit
order is not the file's).  It joins on **(rounded world position, template hash)
together** - unique for 192 of 194 records - auto-detects the sub-level's world offset
`(4, 4, 0)`, and reports how many rotations come back exactly as written plus the
distribution of the differences.  That is the tool that found 9H.24: our `--scratch`
level loses 20% of its rotations to the engine's own re-derivation, while the same
kinds written into a donor body lose 4.3% - the difference is the room sections, which
the 6-unit sample skeleton does not have.

`check_level_symmetry.py <level file> [--skip-last=N]` is the offline validation that
came out of the author's symmetric test arena: it finds the x that pairs the most
placements and checks that every mirrored pair's yaw is mirrored too (a reflection in
x = c negates a yaw).  51 of 51 pairs correct on that level, so the baked-export
recovery's handedness is right - FINDINGS 9H.25.  Pass `--skip-last=N` to leave out
diagnostic fixtures (the rotation ruler is the last 16 records) so they are not paired
with unrelated units.

`check_level_capture_rotation.py <level file> <capture json> [--offset X,Y,Z]` is the
check that was missing (FINDINGS 9H.36): it joins a level file to the engine's own
per-level capture and reports **both** readings of every record's rotation - the
engine's (`w` = the next record's offset 0) and the old one (`w` = this record's own
offset 0) - so a wrong reading cannot pass by accident.  On the shipped crypt room the
correct reading is exact on 177/177 joined units and the old one is wrong on 44; on the
hub it is 460/461 against 207/461.  The single hub miss is a file/capture disagreement
(record 330's `xyz.x` differs between our copy and the captured file), which is what
`--max-bad` exists to acknowledge - never to widen.

`check_rotation_encoding.py` and `check_rotation_rule.py` are the isolation pair behind it.
The first checks the level record's ROTATION against the **code** and against the corpus
(FINDINGS 9H.34); the second is the pre-9H.29 `to_engine_rotation`, whose branch negated
only `xyz` and left `w` positive - kept as the counter-example, so a regression to it is a
test failure rather than a silent 180-degree flip in the shipped levels.

The engine side of that capture lives in the loader repo:
`../GauntletModLoader/src/level_mining.cpp` and
`../GauntletModLoader/mods/functions/LevelProbe/script_main.lua`.  Its call shapes
are copied from the game's own Lua (`Gauntlet-Source-DO_NOT_EDIT/lua`), not
inferred - `LevelAux.units_recursive(level)` for the unit list,
`Unit.local_position(unit, 0)` / `Unit.local_rotation(unit, 0)` for transforms (the
node index 0 is required), `Quaternion.to_elements(q)` for a quaternion's four
components, and `Level.unit_index(level, unit)` for the level's own numbering.

## Modding / packaging

`create_custom_bundle.py`, `create_full_bundle_system.py`, `create_material.py`,
`make_mod_bundle.py`, `make_and_install_bundle.py`, `mod_bundle_builder.py`,
`bundle_rebuilder.py`, `bundle_repacker.py`, `rebuild_bundles.py`,
`replace_all_with_one.py`, `replace_textures_v4.py`, `texture_injector.py`,
`register_custom_bundle.py`, `clone_material.py` **(lib)**,
`clone_native_material.py`, `cubify_unit_template.py`,
`glb_to_template_unit.py`, `obj_to_glb.py`.

## Mod bundles: the container format, and how to validate one

`mod_bundle_builder.py` writes these.  The engine's reader is strict and completely
**silent** when the container is wrong: the bundle is registered, the package resolves, the
game's own `PackageManager` asks for it, and then the load never completes -
`ResourcePackage.has_loaded()` stays false forever and the boot hangs on
`Game:are_all_packages_online(_G.COMMON_GAME_PACKAGES)`.  Nothing is logged.  The
measurements are in FINDINGS 9H.12.

Authoritative layout, per `analyze_package_dependencies.py:parse_bundle`:

| offset | content |
| --- | --- |
| `0x000` | `uint32` resource count N |
| `0x004` | 256 bytes of preamble/padding to `0x104` |
| `0x104` | TOC: **exactly N** x 16 bytes `{u64 typeHash, u64 nameHash}` - **no sentinel** |
| `0x104 + N*16` | payloads back to back, **no alignment padding** |

Every payload, **the first included**, carries the same 36-byte header
`{u64 type, u64 name, u32 flags, u64 streamSize, u32 dataSize, u32 unknown}` followed by
`dataSize` bytes; the next header begins immediately at the end of that data.

Resource 0 being special (a 20-byte header with no type/name) and a repeated (N+1)th TOC
entry are both **wrong**.  They were believed for a long time, and were asserted by
`bundle_inspect.py`, by the loader's `src/bundle_diagnostics.cpp`, by `list_game_bundles.py`
(its docstring and its `toc_end` arithmetic) and by the older blocks in FINDINGS 4 and 9B -
which is exactly why a bundle the engine could not read was reported as having "no
structural problems".

`list_game_bundles.py` now implements the real layout and its output is unchanged by that
correction - except `header_offset` for resource 0, which moved 16 bytes to the true start
of the 36-byte header: the old arithmetic (`0x104 + (N+1)*16 + 20`) lands exactly where the
real `N*16 + 36` does, which is the only reason the wrong model never corrupted the
catalogue.  `bundle_inspect.py` and `bundle_diagnostics.cpp` still implement it and say so
themselves; fixing them is outstanding work.

The package resource blob (`type 0xAD9C6D9ED1E5E77A`) lists the bundle's resources:
`uint32 entryCount`, then per entry `{u64 type, u64 name, u32 dependencyCount}` followed by
`dependencyCount` x `uint32`, then a one-byte `0x01` trailer.  Shipped entries all use
`dependencyCount` 2, where `dep[1]` is the entry name's high 32 bits and `dep[0]` is a
per-package constant.

### Validating a bundle without launching the game

`analyze_package_dependencies.py` parses shipped bundles correctly, so it is a free
oracle.  If a new bundle's numbers do not look like a shipped bundle's, the engine will
not read it either:

```
python3 analyze_package_dependencies.py <bundle> --sample-entries 2

  SHIPPED b22560b172a4cff8 : count=13 off=0x104 parsed=13 packages=13
  BROKEN                   : count=2  off=0x14  parsed=2  packages=0   <- fell back
```

`off=` must be `0x104` and every resource's type/name must decode.  A fallback offset is
the signature of a malformed container.

`check_mod_sources.py` is the first check, before anything is built: it compares every
resource a `mod.json` lists against the game's own copy of the same resource and reports
which are unchanged.  An "edited" file that is byte-identical to the export builds, loads,
comes online and renders exactly as vanilla - it cost a month once.  It exits 1 when a mod
overrides shipped resources and none differ:

```
python3 check_mod_sources.py room_edit_mod/mod.json
   1 of 8 resource(s) differ from the shipped original
```

The chain for any mod, in order, all offline: **`check_mod_sources.py`** (something must
differ) -> **`mod_bundle_builder.py`** (build) -> **`analyze_package_dependencies.py`**
(`off=0x104`, `parse_status ok`) -> **md5 the bundle's blob for the edited resource against
the edited source** (must match, must differ from the export).  Only then deploy.

**And then verify the DEPLOY with md5 too.**  `bundle_control.py --only <Name>` reports
`STATE MATCHES REQUEST` whether or not it actually replaced the file, and the loader
faithfully re-copies whatever is in the game's `mods/bundles/<Name>/` into
`contents/<hash>` - so a stale bundle in the game's mods folder is served as if it were the
new one, with no error anywhere.  That happened here: a rebuild landed in the dev tree
(`FlatPlaneLevel/cf206f623df8eba0`, md5 `47a1ba93...`) while the game still had the previous
build (`md5 43910d7a...`), and a whole test round was spent judging geometry that was not
deployed.  The check is two md5s, and it must be three:

    md5sum <dev>/cf206f623df8eba0  <game>/mods/bundles/FlatPlaneLevel/cf206f623df8eba0
    md5sum <game>/contents/cf206f623df8eba0        # after a launch: the loader's own copy

The `contents/` copy is the one the engine actually reads.  If the game's `mods/bundles`
copy and the dev copy differ, `cp -f` the dev bundle over it and relaunch - that is more
reliable than trusting the deploy summary.

### Authoring level content

| tool | purpose |
| --- | --- |
| `make_plane_glb.py` | writes a flat quad as GLB **in engine space** (XY plane, +Z normal).  `glb_to_template_unit.py` does no axis conversion, so a Blender export arrives standing on edge.  `--grid N` subdivides: `--grid 2` emits a 3x3 grid of 9 verts / 8 triangles, which is **exactly** the native floor block's mesh - the knob to reach for when a collider turns out to be derived from the mesh rather than authored. |
| `glb_to_template_unit.py` | splices a mesh into a native unit and keeps that unit's **trailer** - which carries its physics actor.  Pick the template by what the thing IS: the trailer's actor is imported whole, behaviour included. |
| `level_set_entities.py` | replaces a level's entity table, or one entity (`--replace-at`), and can drop sub-level placements (`--zero-sublevels`).  Verifies that nothing outside the table - and outside the header's own entity-count field - changed.  Rotations it writes are now correct: the quaternion's vector part goes to offsets 60/64/68 and `w` is reconstructed, with offset 0 written as the negative-branch `w`.  Before FINDINGS 9H.18 the last two slots were swapped, so a spec of `[0,0,0,-1]` wrote a 180-degree rotation. |
| `level_decode.py` | reads a `.level` structurally and prints it: the 32-field header, the unit table, the metadata list, the sub-level placements and every section with its size and content profile.  Read-only, and it asserts the format invariants so a file that stops fitting says so.  See FINDINGS 9H.16 - the header is counts interleaved with offsets, not 16 opaque pairs. |
| `sync_mod_kinds.py` | keeps a mod config's `own_units`/`resources` in step with the scene after a renaming pass: a kind the SCENE has and the config does not is UNRESOLVED and dropped from the level, and a kind the CONFIG has and the scene no longer does leaves a stale entry whose unit ships from an earlier build.  Dry run by default (it prints the diff); `--write` applies it, slugging each new base name into its unit path under the directory the config's own units already use and wearing the same template as they do.  `report_scene_bases.py` says what is wrong, this fixes it. |
| `report_scene_bases.py` | the PRE-BUILD RECON: reads an export the way the build will and prints one row per base name - how many nodes, the vertex counts the exporter wrote, how many DISTINCT shapes are behind that name, how many distinct positions, how many nodes carry a rotation, and what the build will do with it (own unit / a game unit / dropped).  Warnings for the three per-name rules that fail only in game: a name covering several shapes (one name is ONE unit, built from the first node - 9H.40), a name nothing resolves (not placed), and a mesh over 65,535 verts (refused, 9H.39).  Run it before a build on a scene someone else changed. |
| `blender_export_glb.py` | exports `build.blend` to the GLB the build reads, then re-reads what it wrote and prints every node's name, translation, rotation and scale so it can be checked against Blender's N-panel.  It **applies modifiers at export time and never in the .blend** (`export_apply`, so the author keeps live geometry-nodes modifiers and curves and the game gets what the author SEES) - and it ends with a WARNING listing every object that arrived with no mesh but could have one, because a mesh-less node cannot become a unit or a placement and that is how the 13 `Road Top` curves went missing (FINDINGS 9H.42).  `--no-apply` restores the old behaviour for an A/B on one file. |
| `dump_textures.py` | runs INSIDE Blender (`blender -b scene.blend --python dump_textures.py -- <out_dir> <manifest.json>`) and writes every image a PLACED object's material uses as PNG, at its own resolution and channel count, plus a manifest of name, size, channels, colourspace, packed size, the materials/objects that use it and **which socket it is plugged into**. The socket is what the material writer needs: Gauntlet materials reference textures by 64-bit hash inside named slots (`diffuse_map`, `normal_map`, ...), so the socket is recorded rather than the Blender material's arbitrary node name.   **NATIVE DETECTION BY UNIT MAP (9H.116):** a custom `LIB_` master (the chain) is included; only names whose `build/unit_map.json` path is props/ blocks/ gameobjects/ ... are excluded.  This is why the chain's packed `2K Medieval Metal 1` maps now ship and the native torch's maps do not. |
| `build_materials.py` | turns what `dump_textures.py` wrote into game-readable `.texture` resources and a `.material`, driven by the same mod config the level build uses. **Diffuse and normal only** - measured over 1,657 shipped materials / 6,623 slot references, `diffuse_map` is 19.5% of every slot reference, `normal_map` next, the only other named slots are `specular` and `glossiness`, and no shipped texture is a packed/ORM map; `height` is dropped always. Diffuse -> DXT1, normal -> ATI2/BC5 (pure-numpy encoders in `resource_tools/texture_tools.py`). The material is a **byte copy of a native one** with the two 64-bit texture hashes patched in place - never a decode/re-encode, because `material_tools` round-trips only 303 of 1,644 shipped materials byte-exactly, and a hand-written 52-byte material crashes world-object shaders. A hash is patched only where it occurs exactly once and 8-byte aligned, and the result is re-read to verify.   **PER-SET MATERIALS (9H.116):** `material_clones`, `material_names` and `material_no_remap_by_set` let each texture set clone a different native material; the chain clones `props/d01_crypt/chains_var01` (diffuse-only) and patches its diffuse hash to the custom basecolor.  A slot the native clone does not carry is skipped, not fatal; only patched slots are shipped. |

| `build_own_units.py` | splices each of the author's meshes into the native template that decides its physics and material, grouping by the node's base name (one unit = one shape).  A unit's collider IS the template's trailer, so where it *sits* is fixed too: on the TEMPLATE's own mesh box, which is corner-anchored, while a Blender object's origin is usually at its centre - so a centred 8x8 tile had its 8x8 collider patch four units away and three quarters of the tile was thin air (FINDINGS 9H.41).  The builder moves each mesh onto that box (x and y only) and writes the vector to `--offsets`; `level_from_glb.py --unit-offsets` then moves every placement back by it, rotated and scaled into the record's frame, so nothing visible moves.  `--no-collider-shift` builds the old way.  **`--force-none`** ignores every role/name/physics-template choice and gives every visual unit the `none` trailer - the oriented-proxy route uses it so only the level's marker records carry collision.  **THE QUILT NOW USES THAT OLD WAY ON PURPOSE (9H.120):** `build.normalize_unit_origins: true` makes every shared unit keep the GLB object's own origin, so the level can consume the GLB instance transform directly and no offset vector is written.  **9H.121 COLLISION EXPERIMENT REVERTED BY 9H.122:** the 0-byte template used was `lights/light` and the centered 248 B template was `characters/orc_juggernaut/abilities/orc_juggernaut_thrown_weapon`; the ability trailer made the scene spin.  Both are gone.  The research candidates for a later isolated test are `props/d01_caves/plank_thick` for the marked bbox and a neutral blob-8 unit for `none`; do not combine them in one build.  A kind's mesh comes from the node the author marked `LIB_<name>` - the master its other objects are instances of - and from the kind's first node otherwise (FINDINGS 9H.43).  A kind can also name its OWN template (`--template`, 9H.45) and edit that template's physics blob in place (`--collider-edit=BASE=scale:0.5,type:4`, FINDINGS 9H.46) - `scale` multiplies the blob's distance words, `type` rewrites the shape word the engine reads, and both are WORD-for-word edits so the trailer never moves.  That is the difference from `strip:`: a collider can now be changed without any byte surgery, and the change is checkable to the byte in the build log.  **BOUNDING BOXES (9H.114):** `--collision-box=auto|dx,dy,dz` writes a record-scale MULTIPLIER M = (desired - 0.05)/template_hull to `--collision-scales-out` and pre-scales the mesh by 1/M, so the collider becomes the box wanted and every instance keeps its visible size; `--collision-template-size=hx,hy,hz` overrides the hull when it is not the template's render bbox; `--collision-z=top|center|bottom` puts a flat patch on the object's visible top (the default centre leaves a thick beam 0.24 sunk).  **`_cbb` IS THE ONLY TRIGGER (9H.115):** a kind gets a box only when a node of its family carries `_cbb`; `collision_family()` reduces `LIB_Plank.001_cbb_mirror` to `Plank`, a marked kind with no configured box defaults to `auto`, and a configured box for an UNMARKED kind is ignored with a log line.  The flag is stripped from unit/base/tag/policy names by `strip_cbb`; it is a build flag, not an identity. |
| `blender_nav_map.py` | **NAV_ COLLISION MAP (9H.123).** Runs inside Blender and evaluates every `NAV_*` object with modifiers. `_walkable` meshes become one native `gameobjects/level_editor/invisible_walkable` plane per polygon; every other NAV mesh becomes one native `gameobjects/level_editor/unwalkable` box per connected component. Writes `build/nav_instances.json`; the NAV meshes are excluded from visual units. |
| `blender_camera_map.py` | **PER-QUILT CAMERA NODES (9H.143).** Runs inside Blender and emits `build/camera.json`: every `NAV_camera*` object's world AABB plus the union AABB of all `*_walkable*` meshes, in the GLB's Y-up frame.  `level_from_glb.py --camera-map` turns each anchor into a native `gameobjects/room_marker/room_marker` whose box is centred on the anchor and fitted to the walkable footprint, with unit data `camera_marker=1` and `id=<node name>`.  The camera marker is an ENGINE VOLUME: it is only selected while the party is inside it, so the node's own tiny cube (7 m above the floor) is used as an ANCHOR, not as the volume.  This avoids re-exporting the whole GLB for one node (a full export renumbers the realized instances).  See `Data/CAMERA_NODES.md` for the full authoring, rebuild and verification contract.  If the `.blend` has no `NAV_camera*` node, the build keeps the previous `build/camera.json` and logs it (delete that file, or the `camera` block, to drop the marker). |

| `build_level_mod.py` | one command from the `.blend` to a deployed, verified bundle: export (optional), one `build_own_units.py` run per own kind, `level_from_glb.py --scratch`, `mod_bundle_builder.py --flat`, `check_deployed_bundle.py`.  It refuses when the `.blend` is newer than the GLB; ALWAYS pass `--export` (what you are looking at in Blender must be what is built).  `--force` no longer bypasses the guard (2026-11-03), and it threads the collider-offset file through both halves, plus the per-kind `templates_by_kind` and `collider_edits` maps (FINDINGS 9H.45/9H.46).  The `build.collision_boxes` map (`{kind: "auto" | [dx,dy,dz] | {"size": ..., "z": "top"}}`) drives the bbox route, but **only for `_cbb`-marked families** (9H.115): it passes `--collision-box`/`--collision-z` to the unit builder and `--collision-scales` to the level (the template comes from `templates_by_kind`), and the builder ignores a box whose kind has no `_cbb` node.  52 kinds / 166 placements were boxed in the 2026-11-03 quilt build (24 planks + 4 supports on the floor patch, 24 standing planks on the `crypt_wall_2c` vertical box; 0 ignored); the 2026-11-02 in-game confirmation stands for those families, and the big scene is deployed but not separately reported.   **QUILT `fill_x` (9H.116/9H.118):** `auto_scale: "cull_fill_x"` scales only the through axis to the declared cell length; y stays 1.0 unless the cross-section would overflow the cell, in which case it SHRINKS just enough to fit (the exact-bounds build: x 1.142456 because the authored hall is 56 of the 64-unit tile, y 1.000000; never a y stretch).  `build.quilt.keep_outside` still keeps a named native wall copy if an author leaves one just outside the cull box, while `LIB_` masters stay culled.  The 03:45 blend build: 456 nodes, 403 records, 14 + 14 native walls (including `_mirror_y`), 60 + 124 Double Chain + 14 elevator chains., so an asymmetric piece is not sheared.  The old `cull_root_fill` read reach from LEVEL_ROOT and applied y 1.419 on the 2026-11-03 quilt.  It also writes `build/unit_map.json` BEFORE the material stage so dump_textures.py sees native vs custom units.  **FINAL DIRECT PLACEMENT MODEL (9H.120, 2026-11-03):** when `build.normalize_unit_origins` is true, each `build_own_units.py` run gets `--no-collider-shift`; shared unit meshes keep their GLB origins, `build/unit_offsets.json` is empty, and `level_from_glb.py` copies every final GLB instance transform relative to `LEVEL_ROOT`.  There is no level-side collider-offset subtraction or post-grid correction.  The quilt's geometry-nodes `Array` hosts are realised as mesh copies tagged `gauntlet_instance_content`, so the level keeps them instead of treating them as duplicate curve hosts.  Final build: 400 records (364 custom, 36 native), 14 + 14 wall records, 55 shared custom units, `fill_x` x 1.142456 / y 1.0, content 64 x 16 x 15.36.  **COLLISION EXPERIMENT (9H.121) REVERTED (9H.122):** the 0 B template was `lights/light` and the centered 248 B template was the orc juggernaut thrown-weapon ability; the ability trailer caused the spinning, so both were reverted.  Next isolated candidates: `props/d01_caves/plank_thick` (`0x71a65a5ff7ddc7e9`) for marked boxes, and one neutral blob-8 unit for `none`.  Current build uses the previous floor/crypt-wall templates.  **NAV_ PROXIES (9H.123):** `blender_nav_map.py` evaluates NAV_ meshes (modifiers included), splits `_walkable` meshes into one native `invisible_walkable` plane per polygon and other NAV meshes into one native `unwalkable` box per connected component, writes `build/nav_instances.json`, and excludes NAV nodes from visual units; `level_from_glb.py --nav-map` appends those native records.  First build: 14 NAV placements, 414 level records (364 custom + 50 native), bundle verified.  **RESOURCE-RESIDENCY FIX (9H.124):** the level-editor units are not guaranteed resident in the caves module; the build now copies the exact `invisible_walkable.unit` / `unwalkable.unit` bytes into our package and the NAV map references `units/custom/duckomp_room/nav_walkable` / `nav_blocker`.  Both NAV resources are present in the bundle (mesh_count 1, verification OK).  **CRASH 9H.125:** the second load died at `RVA 0x270266`, read `0x34`, in `FUN_00670190` because the editor-only units reach the material resolver with a NULL manager.  NAV removed; bootable 400-record build redeployed 06:13:11.  See `Data/COLLISION_AUTHORING_RESEARCH.md`: true mesh colliders need a collision-blob writer; normal custom units with a native trailer are the safe next step.  **DECORATIVE OUTER WALLS (9H.145):** `build.quilt.scale_ignore` names FULL unit paths that are excluded from the auto-scale bounds and the content report (a low wall placed just outside the floor must not shrink the hall), and `build.quilt.keep_outside` keeps the matching mirror copies whose origins fall outside the cull box.  The 2026-11-04 04:39 quilt build: `fill_x` 1.1429 restored, full walls/floor at 64/0, `caverock_wall_low_2c` x16 (8 east + 8 west mirror), 549 records.  **NATIVE MIRROR NODES (9H.148; 9H.146/9H.147 SUPERSEDED):** the 05:22 blend replaced `caverock_wall_low_2c.001`'s MIRROR modifier with a separate **`caverock_wall_low_2c.002` Array object** at (-1.3705, 12.0, 1.5703), so both walls are Array instances tagged native; no rotation/scale override or GLB node offset is used (`build.glb_node_offsets` is disabled; `fix_glb_node_offsets.py` remains for future mirror output).  The 05:24 `--export` build: 543 records / 46,296 B / bundle md5 `6b5a2292450801c7826b60da0c076d4b`; low wall x4 east at 65.566/north 4..16, x4 west at −1.566/north 12..0; east closure unchanged.  The 05:34 `--export` from the 05:33 blend fixed `LEVEL_MIDPOINT` (the mirror object the NAV rail/water blockers use): 543 records / 46,296 B / level md5 `c7ab6c8f3b7f793a650f7ef32ff724b0` / bundle md5 `33eb00f8c6427788f34a352716a04f34`; the NAV rail/water mirrored collision proxies now follow the true midpoint.  The 05:47 final `--export` from the 05:46 blend: 529 records / 45,120 B / level md5 `60f3d980accd2cad475f23e90eca6c37` / bundle md5 `15fb7fdfea29e16e236eed4c0eeba3e9`; low walls unchanged, camera fallback record 526. |
| `build_nav_proxy_units.py` | builds the two **normal-body** NAV proxies for the 9H.127 control: an 8x8 centred plane with `m_caverock_floor_01` wearing the `invisible_walkable` trailer, and a 1x1x1 box in x/y [0,1], z [-1,0] with `m_planks` wearing the `unwalkable` trailer.  This isolates the editor-only BODY (the 9H.125 null material-manager crash) from the trailer.  Deployed 08:05:27, 414 records, 8,101,312 B, verification OK.  `ActorProbe` watches the two hashes (`4d362651ded2a580`, `a34317d4a6e0a29c`).  These are template-shape proxies, not true authored mesh colliders. |
| `collision_map.py` | **THE AUTHOR'S COLLISION MODEL (9H.132).**  `_walkable` meshes are split into 4-vertex planes (a thin box per planar quad; a triangulated quad is recovered by pairing coplanar triangles sharing one edge), and `_cbb` objects become one oriented bbox at the placed object's own geometry.  Everything is computed in the LEVEL's frame: the same `--mesh-frame`/`--placements-frame`, the quilt cull, and the `snap_level_to_grid` snap/scale applied in the node's LOCAL frame (`T * R * (S*grid) * mesh`).  Strict by default: a lone triangle, a non-planar quad or a non-rectangular quad is refused, because one box cannot cover it exactly; `--slice N` covers a trapezoid with N thin rectangles (error ~1/N) and marks the result `approx`.  The manifest carries BOTH the oriented box (`center/rotation/half_extents`) and its world AABB (`aabb_*`), plus `aabb_approx` for when the runtime spawner cannot take a rotation.  `--selftest` uses a synthetic GLB and checks quad/cube/lone triangle/grid/90-degree yaw; the oriented-proxy math (`template_hull`, `proxy_placements`) reconstructs the primitive centre and half extents to 1e-5.  **NAV MASTERS KEEP THEIR ORIGINAL BOX (9H.139):** `placed_nodes()` skips `gauntlet_master` so a LIB_ palette source is not placed twice, but a NAV marker is a collision input, not a palette source.  The skip now exempts `gauntlet_nav`, so an original `NAV_Rail Blocker` master emits its own box alongside its `_mirror_*` copies; without that exemption the master's rail/plank marker silently vanished and only the mirrors collided.  The exemption changes collision records only - `level_from_glb.py` still skips NAV nodes as VISUAL units. |
| `build_collision_map.py` | the CLI for `collision_map.py`: frame detection, the quilt cull (`--quilt-cull WxL,CELL`, the same convention as `level_from_glb`), `--grid build/grid.json`, and JSON/Lua output.  The Lua table is read by `GauntletModLoader/mods/functions/CollisionAuthoring` with `Mods.file.dofile`.  `build_level_mod.py` calls it after `snap_level_to_grid` for `build.collision.mode: runtime` (Lua data for the CollisionAuthoring mod), and BEFORE the level for `build.collision.mode: proxy`: `--proxy-map-out` writes one oriented level record per primitive (42 in the 9H.139 build: 36 walkable + 6 blockers, including the original `NAV_Rail Blocker` masters and their mirrors) and MUST NOT be given `--grid`, because `level_from_glb --proxy-map` feeds them to `snap_level_to_grid` with the rest of the level.  A `gauntlet_master` NAV marker is included by default (`gauntlet_nav` exempts it from the palette-master skip); `--include-masters` remains the blunt opt-in for every master.  The quilt ships `mode: proxy`; the runtime block remains for AABB-only diagnostics.  Proven offline 2026-11-03: the NAV staircase (16 triangles) -> 8 quads (4 exact + 4 trapezoids, `--slice 8` -> 36 strips, 0 source-vertex misses); `export.glb` -> 136 `_cbb` boxes (Plank / Standing_Plank / Wood Support, 0 bbox-corner misses). |
| `build_collision_proxy_units.py` | builds the two **zero-area, rotation-capable** proxy units the oriented collision route places: `collision_walkable_proxy` (floor template `0xea19fa9b9a9dc86a`, hull 8x8x0, 108 B / 3 shapes) and `collision_blocker_proxy` (wall template `0x049c1255ed663e67`, hull 4.003x1.16x6, 136 B / 4 shapes).  The body is a collinear triangle along the template hull diagonal: zero area (draws nothing) but its bbox equals the hull, so the native fitted trailer and the body agree.  Used only by `build.collision.mode: proxy`; the level records carry the rotation and per-axis scale. |

| `rewrap_unit_trailer.py` | preserves a unit's body mesh byte-for-byte and replaces only its trailer from a template: `rewrap_unit_trailer.py <source.unit> <template.unit> <output.unit>`.  It refuses a mesh-count mismatch.  Used for `Elevator Chains`, which has no `LIB_` master and is not regenerated by the GLB expansion.  **9H.131:** the current chain trailer comes from `arena_mod/templates/nocollision.unit` (backup `/tmp/elevator_chains.unit.before-nocollision-v2`); do not rewrap onto `weapon03` or `pile_small`. |
| `arena_mod/templates/nocollision.unit` | a floor template with collision removed by the corrected `build_own_units.py:strip_physics()`: section-1 count 0, **0 B physics**, actor table 0, nav `ignore` (both the ASCII word and its 32-bit thin hash).  `templates.none` and both chain overrides in `quilt_test_mod.json` point here.  The strip removes the blob (size -> 0, matching light/skydome/light_proxies) and its actor entries together, so the suffix (transforms/data/nav/footer swatch) starts where a count=0 reader expects; it refuses section-1 != 0 because that is the skeleton/animation flag behind the 0x28452E crash. |

| `check_deployed_placement.py` | does the deployed level reproduce the GLB, computed with the engine's own arithmetic - every record's rotation against its node (FUN_0042d7f0's matrix) and every unit's mesh against the GLB's in the engine frame.  Pass `--unit-offsets <the build's build/unit_offsets.json>` only when the units were moved onto their template's collider box, or the shifted ones report a mismatch of exactly that vector (FINDINGS 9H.41); with `normalize_unit_origins: true` that file is empty and the level places the GLB instance transform directly (9H.120).  Pass `--collision-scales <build/collision_scales.json>` when a kind wears a bbox collider, or its authored-scale record and pre-scaled mesh report exactly M and 1/M (FINDINGS 9H.114). |
| `glb_to_level.py` | the reverse direction: patches a `.glb`'s transforms back into an existing `.level` against its original bytes, reporting rotation-only diffs rather than writing them. |
| `level_from_glb.py` | builds a level FROM a Blender file: one 72-byte entity record per GLB node, written into a donor's table with every other section byte-identical and the entity count unchanged, and the donor's leftover scenery moved 100 km up rather than deleted.  It keeps the donor's LOGIC (spawn fields, markers, doors, nav blockers) bit-for-bit and only overwrites decoration - overwriting the logic leaves the encounter waiting for waves that never come, which is a hang, not a crash (FINDINGS 9H.21).  The axis handling is two questions, not one: positions follow the LAYOUT's frame (the axis the floors are flat on) and rotations follow the MESH's frame (the averaged vertex normals of the flat meshes), combined as `R_record = F^-1 * R_node * F'`; collapsing them into one flag is what shipped three custom levels with every unit on its side (FINDINGS 9H.22).  `--scratch` writes a level with NO donor at all - our entity table, our metadata, the section skeleton every shipped level shares - so none of the donor's flow, volumes or markers come with it (FINDINGS 9H.23).  A BAKED export (one where Blender applied scale/rotation/location into the meshes, so no node has a transform) is refused with instructions unless `--reference <level export .glb>` is given, in which case the transforms are recovered from the geometry - exactly by a vertex-for-vertex fit where the mesh is the game's own, and from bounding boxes elsewhere (FINDINGS 9H.22.3, 9H.23.1).  Nodes the author marked as scratch - a name containing `IGNORE_NAME_SUBSTRINGS`, default `throwaway`, or any `--ignore SUBSTR` - are not placed, do not vote in the up-axis measurements and never become one of our units (`build_own_units.py` shares the filter); they are reported as IGNORED, not as an unresolved unit name (FINDINGS 9H.37).   **NATIVE MATERIAL 0 (9H.116):** an own_unit with no template is the game's own resource; the level writer now builds `native_paths` (own_units not built) and writes material 0 so the engine uses that unit's own material.  The first native-torch build wrote the default caves_bone_01 material 0x71a5 and would have overridden it.  **ORIENTED PROXIES (2026-11-03):** `--proxy-map FILE` appends the marker records from `build_collision_map.py --proxy-map-out` to `placed` (they are PRE-grid; `snap_level_to_grid` transforms them with the level), each referencing a zero-area proxy unit; the native fitted collider then follows the record's exact rotation and per-axis scale, with no AABB and no runtime spawn. |
| `prepare_native_quilt.py` | Blender-side half of the **native-only quilt** build: crops a campaign scene to the piece box (bbox and placement origin both inside a small XY margin), collapses each composite asset's mesh parts to one object per (base name, world position) - an urn is four objects and a door frame seven, and the level writes one record per node - clones native objects for openings/walls the piece needs but the scene lacks (`extra_copies`, with `rot_z_deg` for the east keydoor frame), and shifts the piece onto its cell corner and floor z=0.  Clones are linked-mesh copies; the source blend is never modified.  Driven by `build_native_quilt.py`. |
| `build_native_quilt.py` | the native-only counterpart to `build_level_mod.py`: every object in the scene is already a GAME unit, so no own units, templates, materials or textures are built.  It resolves each scene kind to a game resource path from the catalogue (`Data/hash_database.json` + the overlays, with `unit_map` overrides for the ambiguous leaves), writes the level with `level_from_glb.py --own-only --mesh-frame engine`, snaps it to the declared 16-unit cells, and ships a **level-only** bundle.  A spec lives at `arena_mod/native_quilt/crypt_encounter.json` (local, like the other build configs); the first piece is the 3 x 3 crypt encounter `crypt_quilt_encounter__xxi_xox_xxx_xxx__01_cryptarena` (N entrance, E keydoor).  It is built but **not registered** yet: its `xi_ox_xx_xx` corner-turn signature does not fit the campaign encounter-room slots (native 2 x 2 four-door smallroom or 3 x 3 largeroom), and registering it makes `quilt_builder` fail with `Failed to find a quilt tile`; re-author to one of those room signatures before adding it to a layout.  For a load/spawn test, `QuiltExtras/script_main.lua` has a `SPAWN_TEST` hook that injects the piece into both tile sets of every `d01_crypt` quilt builder and retries `QuiltBuilder.build` with new seeds until the quilt contains it (logs `PLACED ... as encounter|filler ... on attempt N`).  **The level body must be a quilt piece, not a `--scratch` hub skeleton (FINDINGS 9H.57):** `scratch: false` builds from a patched copy of the shipped `crypt_quilt_largeroom__xox_xex_xix_xex__02.level`, preserving its 10 × 12-byte OBJECT SET table and `modules/d01_crypt/shading_environment`; `--keep-from empty_keep.level` and `--allow-logic` let our keydoor/jump/key/spawn-marker records take the donor slots.  A scratch body crashes at `0x42DE64` (`LevelResource.object_set_names`, read `+0x5c`).  The bundle also needs a `boot_overlay` (`[BootOverlay]` in `bundle.ini`): registering a bundle does not load its package, and an unloaded level resource produces the same NULL object-set lookup.  The 3 x 3 donor's 52 scripted/logic slots (sarcophagus_01, keydoors, room marker, wall doors, super-jump plates, lights, fog, gold/food) are replaced with hidden `crypt_wall_2c` walls; the source's sarcophagus_01/big_sarcophagus/mummy_corpse/coffin families are dropped. The 48 x 48 crop keeps 310 of our placements; the deployed level is 421 records / 38,912 bytes. |
| `plane_mod/` | the worked example: a flat plane as a campaign room.  **Read its README before reusing any file in it** - several are superseded and one is the build that crashed the level load. |

`bundle_control.py` puts the game's bundle state into exactly a declared set.  There are
three places per bundle - the folder, the `contents/<hash>` copy, and the
`bundle_database.data` rows - and removing the folder alone leaves the other two live, so
always drive it with `--none` then `--only <Name>` for a single-variable test.

`level_probe_mod/mod.json` is a one-resource bundle for testing the pipeline itself rather
than any particular asset; `room_edit_mod/mod.json` is the real one.


## Libraries (imported by the above)

`list_game_bundles.py` **(lib)** - bundle/database parser + **the catalogue
builder** (`--only resources` regenerates `../Data/bundle_manifest/03_...txt` and
`04_...csv`); `bundle_tools.py` **(lib)**; `unit_to_obj.py` **(lib)**;
`unit_to_gltf.py` **(lib)**; `gltf_to_unit.py` **(lib)**;
`create_texture_package.py` **(lib)**; `clone_material.py` **(lib)**.

## Reading a resource for what it uses

`hunt_unit_textures.py` - point it at a depot `contents/<bundle-id>` file and a
resource, and it lists what that resource references.  It picks the right entry
when one name hash carries several types (bones/unit/material, `--type`), matches
body references against the **bundle's own TOC** (so references we cannot name
yet show up as targets), names what it can by convention (including Stingray's
`m_<name>` material form), and with `--materials` decodes referenced materials
for their texture slots.  This is how `characters/demon_overlord_mini` was shown
to inherit `characters/demon_heavy`'s maps (`FINDINGS.txt` #38).

```bash
python3 hunt_unit_textures.py \
  --bundle <game install>/contents/<bundle-id> \
  --name characters/demon_overlord_mini/demon_overlord_mini --type unit
```

## Probing one resource directly

`probe_resource.py` - the one-shot version of the above: give it a name and it
dumps what the resource *says* (printable strings) and what it *points at*
(every 8-byte window matched against **every name we hold**, not just the
bundle's TOC, so cross-bundle references resolve too).  Use it to ask whether a
body is text or binary before building a vocabulary around it.

```bash
python3 probe_resource.py --name characters/mummy_priest/mummy_priest \
  --type state_machine --strings 20 --refs 25
```

`unit_physics.py` - read what collision a `.unit` actually carries.  It splits the trailer
with the **verified** offsets (the physics byte array is the SECOND section: size at
trailer+4, bytes at trailer+8), prints the blob's preamble and int16 body, parses the actor
table after it, and labels every thin hash it recognises (`murmur64(name) >> 32`: `static`,
`default`, `floor`, `wall`, `stone`, ...).  It also prints the template's render-mesh bbox
and the measured collider estimate, and says where that estimate stops being exact (the
pillar's compiled hull is smaller than its mesh).  FINDINGS 9H.114.

```bash
python3 unit_physics.py ".unit orig/0x6369abda98cf91a5.unit"
python3 unit_physics.py ".unit orig/0xf8d74c42991589b7.unit" --json
```

`physics_catalogue.py` - inventory every `.unit`'s collision payload without inventing geometry.
It decodes the **real** trailer fields (section 1, blob size/format/count, actor table,
thin-hash properties/material/nav), the mesh block's 16-byte **submesh** ranges (material,
index range, shape index - not colliders), the render bbox and the box-collider estimate.  It
marks the int16 blob body as OPEN because 9H.49 proves that body does not author the size or
shape kind.  The 2026-11-03 run catalogued 849 units into `Data/physics_catalogue.json`; the
custom standing plank is 0 B / 0 actors, the floor proxy 108 B / 3, the wall proxy 136 B / 4.

```bash
python3 physics_catalogue.py ".unit orig" arena_mod/templates arena_mod/units \
  --out ../Data/physics_catalogue.json
```

## Subdirectories


`resource_tools/` - the per-type resource read/write suite.  It is a **package** (17 modules -
`timpani_tools.py` is the newest: the `.timpani_bank` container, both of its layouts, the
68-byte per-sound header and the `.stream` stitch, per FINDINGS 71.  `selftest` walks every
bank in an export and reports its layout)
because these are imported by their neighbours rather than run, so a new resource-format tool
belongs in a module here rather than in a new top-level script (6 scripts import this package).

| module | what it holds |
| --- | --- |
| `level_tools.py` | `Stingray .level resource decode/encode` - the sectioned container, entity table included. |
| `unit_tools.py` | `Stingray .unit resource tools` - full Blender round-trip. |
| `material_tools.py` | Encodes a material dict back to the binary blob. |
| `texture_tools.py` | Converts every `.dds` / `.texture` in `src_dir` to PNG in `out_dir`. |
| `strings_tools.py` | `Stingray .strings resource decode/encode.` |
| `font_tools.py` | `Stingray .font resource decode/encode.` |
| `package_tools.py` | `Stingray .package resource decode/encode.` |
| `bones_tools.py` | Exports a skeleton as a simple JSON armature definition. |
| `shader_tools.py` | `Stingray .shader resource decode` (read-only). |
| `particles_tools.py` | `Stingray .particles resource decode` (partial). |
| `animation_tools.py` | `Stingray .animation resource decode` (partial). |
| `config_tools.py`, `lua_tools.py` | Round-trip checks for the two text-ish types (an extracted config sample, a trivial Lua program). |
| `mesh_tools.py`, `physics_tools.py` | Record that `.mesh` and `.physics` are **NOT standalone types** in Gauntlet Slayer Edition. |
| `__init__.py` | `Stingray/Bitsquid Resource Tools for Gauntlet`. |

`phys_blob.py` is the **historical** physics-trailer module (FINDINGS 9H.46).  Two things
in it were corrected on 2026-11-02 (9H.114): the trailer offset (the blob starts at
trailer+8, not +16) and the attribution of `FUN_006f2fe0` (it is a **cloth** dumper, not
the unit actor serialiser).  Treat its `edit_blob()` helpers as unverified and use
`unit_physics.py` for inspection.

`plane_mod/` and `level_probe_mod/` are **mod trees, not tool families**.  `plane_mod/make_room_levels.py`
is the one tool among them: it takes a donor room and retargets or shrinks its placement records,
leaving the entity table untouched.  Everything else in those directories is built content
(`.level`, `.unit`, `.glb`, `mod.json`) and is gitignored, so read `plane_mod/README.md` before
reusing any file in it.

The findings and the catalogue no longer live here - they are in the repo's
**`Data/`** tree: `Data/FINDINGS.txt`, `Data/DEP/`, `Data/*_overlay.json`,
`Data/hash_database.*`, `Data/bundle_manifest/` and `Data/matches.tsv`.

## The name indexes (`../Data/bundle_manifest/06_`, `07_`)

`make_name_index.py` writes two readable views of the recovered names alongside the
catalogue, which is keyed by hash and therefore the wrong way round for reading:

```bash
python3 make_name_index.py                 # 06_names_by_name.txt  (alphabetical by name)
                                           # 07_names_by_type.txt  (grouped by type)
python3 make_name_index.py --mode type     # only the grouped index
python3 make_name_index.py --stdout        # print instead of writing
python3 make_name_index.py --all           # see below
```

One row per name: the name, the hash, and every type the name carries - a unit, its
bones, its material, its lua and its state machine all share a hash, because the
hash *is* the name.

Output is column-aligned for reading.  `--tsv` gives tab-separated rows instead,
for `grep`/`cut`/`sort`.  The name column is sized to the 90th percentile of name
lengths rather than the longest name, because one 150-character shader chain would
otherwise pad most of the file into blankness.

`--all` merges in whatever the catalogue's own `name` column holds as well as the
overlay.  In practice that changes nothing, because `list_game_bundles.py` builds
that column *from* this same overlay; it exists for a catalogue built fresh from
the game without it.

It reads only `04_bundle_resources.csv` and `resource_name_overlay.json`, so it
needs neither the game installed nor any of the mining state, and it can be
regenerated after every batch of new names.

## Regenerating the catalogue after recovery work

The manifest is a *derived* artefact: everything under `../Data/bundle_manifest/` is built from
the game install, `resource_name_overlay.json` and `matches.tsv`, and the whole lot can
be rebuilt in about a minute.  Run it in this order - `09_`/`10_` must precede `08_`,
which reads the master list to count the unreachable.

```bash
python3 ../hashcracker/tools/merge_matches.py ..   # matches.tsv -> overlay
# Check the score line here: the shipped game is 75 bundles / 20,000 rows.  Seeing 76 /
# 20,040 means an installed mod bundle slipped in.  `--shipped-only` does NOT exclude it,
# because the LOADER writes that bundle's own rows into bundle_database.data - so exclude
# it by the 16-hex name of its file in contents/ (same id as mods/bundles/<Name>):
python3 list_game_bundles.py --shipped-only --exclude-bundle <mod-bundle-id>  # -> 00_..05_
python3 make_name_index.py                         # 04_csv + overlay -> 06_/07_ indexes
python3 reachability_audit.py                      # named refs        -> 09_/10_
python3 make_progress_report.py                    # everything        -> 08_progress.txt
python3 ../hashcracker/tools/build_targets.py      # catalogue         -> targets_*.txt
```

`list_game_bundles.py` writes `00_file_tree.txt`, `01_bundle_files.txt`,
`02_bundle_database.txt`, `03_bundle_resources.txt`, `04_bundle_resources.csv` and
`05_summary.txt`; `--only resources` is the shortcut when only `03_`/`04_` need moving.
The two exports are the other half of the same idea:

```bash
# one command: dump + decode every openable view (dds hardlinks, png, mp3, glb, level)
python3 export_all_resources.py --dds-view --convert --jobs 8

# or the two steps on their own
python3 export_all_resources.py --dds-view         # -> <the export dir you pass>
python3 convert_export.py --jobs 8 --overwrite     # -> that folder's view/{png,mp3,glb,level}
```

Current state of the view tree: **478** dds, **579** png, **7** mp3, **359** unit
glb (`view/glb`) and **256** level glb (`view/level`; 151,948 nodes, 6.28 M
triangles). The 7 `.unit` files with no `.glb` are genuinely `mesh_count == 0`
(logic-only units).

`export_all_resources.py` skips files that already exist, so a re-run only writes what a
new name has changed; delete the folder (or move it aside) for a genuinely clean tree,
because a resource whose name changed would otherwise leave its old file behind.

Current state: overlay **6,893** names - catalogue **17,880/20,004 rows named (89.38%)**
- **915** unique unresolved hashes (see `../Data/FINDINGS.txt` #61-63).

Note: `list_game_bundles.decompress_bundle` tolerates the older **Pre-Slayer
packing** (raw 64 KiB chunks mixed with zlib chunks), so older depot snapshots can
be parsed too. `hashcracker/generators/scan_depot_names.py` harvests names from any
install/depot with a colon-tolerant filter - that is how 549 more names were
recovered from a 2015-01-21 depot snapshot.

## The engine binary (Ghidra)

`gauntlet.exe` is already imported and analysed in `~/tools/ghproj/Gauntlet.gpr`.  Ghidra 12 runs
`.py` scripts through PyGhidra, which needs its own venv, so use the launcher (on first run it
creates `~/.config/ghidra/ghidra_12.1.4_PUBLIC/venv` and asks to install PyGhidra - answer `y`):

    JAVA_HOME=~/tools/jdk python3 ~/tools/ghidra_12.1.4_PUBLIC/Ghidra/Features/PyGhidra/support/pyghidra_launcher.py \
        ~/tools/ghidra_12.1.4_PUBLIC -H ~/tools/ghproj Gauntlet -process gauntlet.exe -noanalysis \
        -scriptPath scripts/ghidra -postScript <script>.py

`-noanalysis` reuses the existing analysis, so a run is seconds, not minutes.  Output is plain
stdout: redirect it to a log and grep it.

| script | purpose |
| --- | --- |
| `xref_strings.py` | find engine strings, their xrefs, and decompile the functions referencing them.  How the collision vocabulary (`Dynamic physics enabled ...`, `Invalid actor ...`, `collision_filter`) was read. |
| `binding_lookup.py` | resolve a **Lua binding name** to the function it registers and decompile *that*.  Finding the string only lands you in a hundred-line registration table; the third argument of the matching line is what you want.  This is how `World.load_level` -> the level loader was reached. |
| `decompile_at.py` | decompile the function containing an address and list its callees.  The navigation tool: edit `TARGETS`, re-run, walk the call graph one hop at a time.  It disassembles and creates a function when the address is still a bare label, which registered binding implementations usually are. |
| `decompile_spawn_bindings.py` | decompile `PhysicsWorld.spawn_box` (`0x004E1430`), `spawn_plane` (`0x004E1890`), `spawn_sphere` (`0x004E1D20`) and the Lua helpers they call.  This is how the binding argument shapes were named (world + two Vector3 for box/plane, world + Vector3 + number for sphere, optional strings = physics-properties/filter/material).  It also prints the string xrefs in the registration table. |
| `decompile_spawn_helpers.py` | the shape constructors and lookup tables behind those bindings (`FUN_0068bb70` box, `FUN_0068bc60` plane, `FUN_0068bd50` sphere, `FUN_0065b540`/`0065bad0`/`0065b680`).  The first explicit argument of each constructor is the size field, which is the evidence for `spawn_box(world, position, half_extents, ...)`. |
| `physics_probe.py` | search every instruction for scalar constants (that is how the unit signature `0x00010090` located the unit *writer*), plus actor-field string xrefs. |
| `scan_offsets.py` | scan every instruction for a set of struct offsets and report the functions that reference two or more.  Used to hunt the unit loader by its own array offsets (`+0xbc`/`+0xc4` actor table, `+0x14c`/`+0x154` meshes).  Effective but noisy - unrelated structs share small offsets - so it is a pointer to candidate functions, not a proof. |
| `find_typehash_refs.py` | locate a 64-bit resource **type hash** in the binary's data and decompile what references it.  Result on this build: **no type hash appears as an 8-byte constant at all** - the engine hashes the type NAME at runtime (which is what `FUN_0062a040("level")` in the level loader is doing), so this route is closed and is recorded so it is not retried. |

A scalar scan over every function in the binary takes under a minute, so whole-program searches are
practical.  Findings worth keeping go into FINDINGS 9H.17, not into the log.

