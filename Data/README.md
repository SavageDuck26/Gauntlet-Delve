# Data/ - every finding, in one place

Everything the reverse-engineering produced. None of it is derivable from the repo
alone - the databases, the overlays and the catalogue are built from the game - so
it is all versioned here, apart from the two local-only entries at the end of this
file (a regenerable cache and a set of reference images).

## Sources (canonical)

| file | what it holds | built by |
| --- | --- | --- |
| `hash_database.json` | 142,060 `name -> hash` pairs - the name dictionary the catalogue resolves against | `scripts/build_hash_database.py` |
| `matches.tsv` | the append-only hit log every crack appends to (`<hash>` TAB `<name>`) | the `hashcracker` engine |

## Derived from the sources + the game

| file | what it holds |
| --- | --- |
| `resource_name_overlay.json` | recovered resource names (`hash -> name`); the tooling loads this |
| `bundle_name_overlay.json` | recovered *bundle* names |
| `bundle_manifest/` | the resource catalogue: `00_file_tree` ... `13_missing_by_hash` |
| `runtime_units/` | per-level engine capture: one JSON per level - what the running engine reports for each unit's position and rotation. 27 shipped levels, 67,682 units, plus `modules_d01_hub_room_custom_duckomp_room.json` - our own arena, captured after the 9H.36 fix, which reports the authored quaternions exactly. This is what settled the `.level` rotation decode (FINDINGS 9H.6, corrected in 9H.36) and what the manifest is for |
| `unused_quilt_pieces.txt` | the 231 quilt pieces no shipped layout names, split into **usable if named** and **malformed** - the working list behind the quilt findings (FINDINGS 9H.8/9H.9) |

## Documents

| file | what it is |
| --- | --- |
| `FINDINGS.txt` | the master document - every format finding, in order (the research log) |
| `LEVEL_RECORD_LAYOUT.md` | **the authoritative `.level` unit-record field map** - the 72-byte record, which fields belong to which unit, the engine addresses behind it, how to check a level against the engine, and the traps (FINDINGS 9H.36) |
| `CUSTOM_ASSET_LOADING_FINDINGS.md` | the in-game-proven custom unit / material / texture recipe, plus the working bounding-box collision route (§11.4) and the final direct-instance placement model (§11.7, FINDINGS 9H.120), the reverted collision-template experiment plus the isolated next-test plan (§11.8, FINDINGS 9H.121-9H.122), the NAV_ proxy collision map, the editor-unit crash, the collision-authoring/Ghidra research (§11.9, FINDINGS 9H.123-9H.126, `COLLISION_AUTHORING_RESEARCH.md`), and the 08:28 animation crash plus the corrected zero-collision `strip:` template (§11.10, FINDINGS 9H.131) |
| `CAMERA_NODES.md` | **the camera-node decode and authoring contract** — `gameobjects/room_marker/room_marker` + `camera_marker` unit data, the property-list section and key hashes, the quilt-block runtime path (safe) vs the room-level path (suppresses the room node), the `NAV_camera_node` → active per-quilt volume route, the `blender_camera_map.py` probe and `--camera-map` build, verification, and the limitations (a single marker has no graph neighbour, so `clamp_to_room` does not hard-clamp).  FINDINGS 9H.143, commit `d733411` |
| `DEP/` | archived, superseded modding docs - see [`DEP/README.md`](DEP/README.md) |

## Local-only (on disk, never published)

| file | what it holds |
| --- | --- |
| `kind_materials.json` | `scripts/level_from_glb.py`'s `kind -> the material the shipped levels use for it` table, which is how each placement gets a material the engine can actually resolve for that kind. It is a **cache**, not authored data: the tool rebuilds it by rescanning the exported levels whenever the file is missing, which is why it is gitignored rather than versioned. |
| `Stingray_Documentation/` | reference images extracted from the Stingray docs (`.gitignore` and `.git/info/exclude`). |

## Capturing `runtime_units/` (needs a game run, not a script)

The engine has to be run with the `LevelProbe` mod from `GauntletModLoader`. Loading
a level makes the engine report that level's units through its own API, and the
loader writes one JSON per level under `<game>/binaries/levels/`. Copy them here:

```bash
cp "<game>/binaries/levels/"*.json Data/runtime_units/
```

Each file is named after the level the engine loaded and holds `index`, `pos`, `rot`
and `name_hash` per unit - the values are exactly what the engine returned, nothing
recomputed. `name_hash` is `Unit.debug_name(unit)`, the same value a `.level` carries
at record offset 32, which is what makes the join possible.

The captured set is the campaign: all crypt / caves / lava rooms and arenas plus the
campaign's menu and loadout screens. Not captured, because they never came up in
play: the four `room_crypt_floor3_*_wing` rooms, `room_lava_floor3` and
`room_lava_floor_10_boss_felix`.

## Regenerating the catalogue

From `scripts/` (order matters - `09_`/`10_` feed `08_`):

```bash
python3 ../hashcracker/tools/merge_matches.py ..   # matches.tsv -> overlay
python3 list_game_bundles.py                       # install + overlay -> 00..05
python3 make_name_index.py                         # 04 + overlay      -> 06 / 07
python3 reachability_audit.py                      # named refs        -> 09 / 10
python3 make_progress_report.py                    # everything        -> 08 (+ 11 / 12)
python3 ../hashcracker/tools/build_targets.py      # catalogue         -> targets_*.txt
```
