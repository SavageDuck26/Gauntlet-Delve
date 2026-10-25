# hashcracker

A multithreaded **MurmurHash64A** brute-forcer for Gauntlet resource/bundle
*names*. Bundle filenames and resource-name hashes are `MurmurHash64A(path, 0)`
(lowercase, little-endian); given a set of target hashes this tool enumerates
candidate paths from templates + word lists and reports the ones that match.

It is the fast complement to the Python toolchain
(`../scripts/crack_*_names.py`): where Python handles a few million
candidates, this handles **billions** in seconds.

## Engine lineage (synced 2026-10-21)

`src/` is shared with the `HD2-Hashcracking` fork, so the two projects run the
same engine.  The 2026-10-21 sync brought over:

* **`--preserve-case`** - candidates are hashed exactly as written instead of
  being folded to lowercase.  Gauntlet/Stingray resource paths are folded
  before hashing, so the default here is unchanged; the flag exists for
  case-sensitive namespaces (Helldivers 2).
* **`--thin`** - targets are 32-bit ids (`Hash.Thin()`), and a candidate matches
  when the **top half** of its 64-bit hash equals the target.  Hits still print
  the full 64-bit hash.
* the matching GPU/WGSL and `substitute`/`mutate` paths, plus the cross-check
  test vectors for `filediver`/HD2 ids.

Gauntlet behaviour is unchanged: `cargo test --release --offline` is 10/10, and
an uppercase candidate still matches a lowercase Gauntlet hash by default but
not under `--preserve-case`.

## Layout

```
hashcracker/
+-- src/                  Rust: murmur.rs, pattern.rs, arena.rs, gpu.rs (WGSL), main.rs
+-- tools/                target + vocabulary builders (the maintainer entry points)
|   +-- build_targets.py      catalogue -> data/vocab/targets_<type>.txt
|   +-- merge_matches.py      ../Data/matches.tsv -> ../Data/resource_name_overlay.json
|   +-- make_*_vocab.py       one word-list builder per family (tex/lvl/par/unit)
+-- generators/           candidate generators (name-derived, context constrained)
|   +-- targeted_*.py         per-family generators (anim, unit, level, tex, gui...)
|   +-- *_cands.py, *_check.py, scan_bundle_paths.py   supporting miners
+-- legacy/               superseded scripts, kept for reference (see legacy/README.md)
+-- data/                 generated vocabularies + targets (see data/README.md)
+-- Cargo.toml, Cargo.lock
+-- README.md, SCRIPTS.md
```

The shared, append-only hit log is **`../Data/matches.tsv`** (`<hash>\t<name>`),
tracked alongside the overlay it is merged into.

Every run writes its hits there **as it finds them** (`--matches ../Data/matches.tsv`,
appended live and de-duplicated by hash) — a recovery is never held back for a later
pass or a batch commit, because a name that lives only in a `/tmp` log is a name the
next session has to find again.  The one exception is a **coverage control**: a
*synthetic* name hashed to prove a shape is reachable.  Those go to `/tmp`, since
writing them to the log would put an invented name into the record.

See **[SCRIPTS.md](SCRIPTS.md)** for every script and when to use it.

## Current state (2026-10-25)

* overlay: **6,983** names - **822** unique unresolved hashes
* catalogue: 20,000 shipped resources, **18,083 named** (90.42%), 1,917 unnamed rows
* GPU: **1,887 M candidates/s** measured on the `postail5` shape (RTX 4060 Laptop,
  NVIDIA Vulkan, driver 595.99.02); 1.1-2.7 G/s across the shapes measured so far,
  against ~0.15 G/s on 12 CPU threads

Remaining by family (unique hashes per type; a hash shared by several types -
`material`+`unit`, `material`+`texture` - counts once in the 822 total):
`animation 282 - texture 241 - shader_library 106 - material 80 - particles 67 -
unit 37 - timpani_bank 37 - shader 36 - level 8 - flow 1`.

The last batch came from **the vocabulary in the slot, not the size of the space**:
`sweeps/wide_pool.sh` replaces the 9,035-form strings pool of the two
`tools/gpu_hour.sh` nets with `tokens_big.txt` (80,000 tokens) and lifts their corpus
recall from 2.8 %/0.1 % to 34-40 % - nine names for thirty minutes
(`FINDINGS.txt` #70).

**One at a time**: the engine will happily use the whole machine, so run a
single instance - two at once halve each other's throughput.

For the uniform families the win is **context conditioning**, not brute force:
pin the fixed part of the name in the pattern and escalate one field at a time
(`FINDINGS.txt` #37 - the level schema crosses to
68 G globally but is 1,780 candidates as a closed form per (env, sub) context).

That set is now limited by **missing source data**, not by generation strategy -
the shipped Lua, bundle bodies and binaries contain no further name material.
The audit of everything tried (and why it failed) is in
`../Data/FINDINGS.txt` #17.18-17.20 and #18.

## Build

```bash
cargo build --release            # (offline: cargo build --release --offline)
```

## Prepare inputs

Legacy (superseded by `tools/build_targets.py` + the `tools/make_*_vocab.py`
builders - kept in `legacy/` for reference):

```bash
python3 legacy/prepare.py \
  --csv  ../Data/bundle_manifest/04_bundle_resources.csv \
  --lua  <game install>/Gauntlet-Source-DO_NOT_EDIT \
  --binaries <game install>/binaries \
  --out data
```

Current workflow - see [SCRIPTS.md](SCRIPTS.md) for the full index and
[`data/README.md`](data/README.md) for the vocabulary files:

```bash
python3 tools/build_targets.py          # targets_<type>.txt from the catalogue
python3 tools/make_tex_vocab.py         # one vocabulary per family (tex_*, lvl_*, ...)
python3 generators/targeted_unit.py     # name-derived candidates
```

## Crack

```bash
./target/release/hashcracker crack \
  --targets data/targets.txt \
  --list d=data/dirs.txt --list n=data/names.txt \
  --list p=data/prefixes.txt --list s=data/suffixes.txt \
  --pattern '%d/%n' --pattern '%d/%n%s' --pattern '%p/%n%s' --pattern '%n%s' \
  --matches ../Data/matches.tsv
```

Matches are **streamed to `--matches` (the repo's shared log is
`../Data/matches.tsv`) the moment they are
found** - one TSV line each, `<hash-hex><TAB><name>`. The file is opened in
append mode and its hashes are loaded at start-up, so **re-runs never write a
duplicate**. Just sort it however you like:

```bash
sort -k2 ../Data/matches.tsv
```

### Pattern language
`%X` is a slot bound to a word list via `--list X=FILE`; `%%` is a literal `%`.
A slot is **locked** within a pattern, so `characters/%n/%n_diff` expands to
`characters/<w>/<w>_diff` for each `w`. Generation is index-addressed
(mixed-radix) so the whole space is evaluated in parallel with rayon.

Common slots: `%d` dirs, `%n` names, `%p` prefixes, `%s` suffixes, `%k` numbers.

### Other options
`--threads N`, `--exclude F` (skip already-solved hashes), `--limit N` (cap per
pattern, for testing), `--safe` (reference CPU path - build each name the long way
and hash it - for diffing the fast path against it).

### Performance
The hot loop is division-free: each thread is handed one contiguous slice of the
index space, decodes its start index once (mixed-radix), then walks it with an
**odometer**. Compiling a pattern also flattens every byte it can emit into one
padded *arena* (`src/arena.rs`); each candidate is then copied into a slacked
per-thread buffer eight bytes at a time and hashed with a masked-tail hasher, so
no string is allocated and no byte is touched twice. Target lookup is a small
open-addressed `u64` array (no SipHash; `0` marks an empty slot, and a `0` target
hash is rejected because `murmur("")` is `0`).

Measured on an AMD Ryzen 5 5600G (6C/12T, `-C target-cpu=x86-64-v3`), best of six
interleaved runs, against the previous implementation (`--safe` still runs it):

| pattern | before | after |
| --- | --- | --- |
| `%a_%b` | 231 M/s | **289 M/s** |
| `characters/%a/%b_diff` | 190 M/s | **230 M/s** |
| `%a/%b/%c` | 185 M/s | **245 M/s** |

A second machine (a 16-thread laptop) showed +19-34 % on the same change, so the
gain is not microarchitecture-specific, and `--safe` output is byte-identical to
the fast path on 2,789 planted names.

**`bench`** times one stage of the loop, which is how the above was targeted:

```bash
hashcracker bench --list a=data/names.txt --list b=data/names.txt \
  --pattern '%a_%b' --phase 6 --threads 12 --limit 50000000
```

`--phase 0` walks only, `1` adds the emit, `2` the hash, `3` the probe (the old
path), `4` the arena fill, `5` the padded hash, `6` the probe (the current path).
In every pattern measured, **emission dominates (~70 %)** and the hash is ~25 %,
which is why the copy - not the hash - is where the work went.

`--safe` forces the reference path (build the name into a `Vec`, then hash it; no
GPU, no arena) so the two can be diffed over the same space.

## GPU acceleration (optional, automatic)

When a Vulkan adapter with 64-bit shader integers is available the pattern
evaluation runs on the **GPU** (wgpu + WGSL); otherwise it silently uses the
CPU. Force it with `--gpu` (fail if unavailable) or `--cpu`.

```bash
./target/release/hashcracker crack --targets data/vocab/unresolved_targets.txt \
  --list d=data/dirs.txt --list a=data/vocab/medium_dict.txt --list b=data/vocab/medium_dict.txt \
  --pattern '%d/%a_%b' --matches ../Data/matches.tsv      # picks GPU automatically
```

Measured on an AMD RX 6600 XT (RADV): **~1.12 G candidates/s** for `%a_%b` and
~0.89 G/s when the pattern carries literals, versus ~0.23-0.29 G/s on 12 CPU
threads - i.e. roughly **4-5x**. A discrete NVIDIA card measures ~2x the RX 6600
XT again (an RTX 4060 Laptop: **2.5-2.6 G/s** / 2.0 G/s on the same two patterns).
A 42-billion-candidate sweep takes ~34 s.

Correctness: the kernel only ever reports candidate **indices**; the host
re-emits each index from the same arena and re-hashes it before recording, so a
GPU arithmetic bug can never write a wrong name. `crack --gpu` output has been
diffed against the fast CPU path on a 2,789-target planted space and against
`--safe` - both byte-identical.

Implementation notes (src/gpu.rs):

* The kernel reads the *same* arena the CPU hot loop uses (`src/arena.rs`), built
  once at compile time, so the two paths cannot drift apart.
* Pass 1 sums the candidate's length from the slot table instead of walking every
  op (only slots can change it); pass 2 pulls a 32-bit blob word and drips bytes
  out of it, so it does one storage load per *four* bytes rather than one per byte
  (that alone was worth +9-27 % on NVIDIA; RADV barely noticed).
* Cost is **proportional to the bytes hashed**, not to a fixed per-candidate cost:
  doubling the word lists (same slots, same number of picks, 32 -> 65 byte
  candidates) halves the rate exactly - ~4.5 G Murmur blocks/s either way on the
  RX 6600 XT. Nor is it load- or batch-bound: removing inner-loop loads changed
  nothing measurable, and the rate is flat from 16 to 1024 iterations per thread.
  Leverage is therefore bounded: two engine processes on one card raise the
  *combined* rate by only 14% (1112 -> 1267 M/s), so interleaving candidate chains
  has little headroom, and the hashcat fork is not the answer either (it cannot
  express N-way token products).
* MurmurHash64A needs 64-bit multiplies -> the device must expose
  `wgpu::Features::SHADER_INT64`.
* Dispatches are sized to ~0.3 s of work because amdgpu's scheduler watchdog
  kills long-running dispatches (a standard batching trick).
* WGSL gotchas worked around: `meta` is a reserved word; integer literals above
  `i64::MAX` cannot be represented (the 64-bit constants are stored as negative
  `i64` bit patterns and `bitcast` to `u64`); shift amounts must be `u32`;
  mixed-width literals need explicit `u64(...)` conversions.
* Patterns with more than 8 slots fall back to the CPU (the compiler accepts up to
  16; more than that is an error rather than an index-out-of-bounds panic).


Keep only dictionary words that actually occur in a corpus (aho-corasick):

```bash
./target/release/hashcracker mine --dict data/names.txt --corpus some.bin ...
```

## Context-driven generation (preferred over cartesian sweeps)

Blind sweeps burn GPU time on candidate spaces of 1e12+. The shipped Lua is the
naming authority for the game, so constrain candidates with it instead -
millions of candidates, seconds of runtime, and hits the cartesian scripts miss
entirely (4-token clips like `axe_move_walk_left_back`, extension-less Lua
paths, unit/material names referenced as Lua strings).


| tool | what it generates |
| --- | --- |
| `tools/build_targets.py` | `data/vocab/targets_<type>.txt` + `unresolved_targets.txt` |
| `generators/derive_cands.py` | Lua file paths, all Lua string literals, known dir x Lua leaf |
| `generators/lua_ability_cands.py` | `ability_selection` keys (bare Lua identifiers) x anim shapes |
| `generators/targeted_anim.py` | edit-distance-1 of each unit's own clips + cross-unit transfer |

### Two traps this tooling exists to avoid

1. **Never measure "unresolved" against the overlay.** The catalogue
   (`bundle_manifest/04_bundle_resources.csv`) resolves names from
   `hash_database.json` (142k entries) *plus* both overlays. A target file built
   as "hash absent from `resource_name_overlay.json`" overstates the unknown set
   by thousands of entries, and a stale target file silently reports
   `new matches: 0`. Targets = *rows whose catalogue `name` column is empty*
   (`tools/build_targets.py` does exactly this).
2. **Table keys, not just string literals.** Ability names, quilt pieces and
   status effects are bare Lua identifiers - invisible to string mining. Mine
   `^\t+key\s*=` inside the relevant tables as well.

`tools/merge_matches.py` folds `../Data/matches.tsv` into the overlay, then re-run
`list_game_bundles.py --only resources` (in `scripts/`) to refresh
`03_bundle_resources.txt` + `04_bundle_resources.csv` with the new names.

### What the Lua gave up

| family | result |
| --- | --- |
| `lua` | every `*.lua` path minus the extension resolves the whole family |
| `material` / `unit` | Lua string literals (paths referenced by tables) |
| `animation` | edit-distance-1 from a unit's own clips (`_backward`, `_enter/_exit/_init`) + cross-unit clip transfer + ability-table keys |
| leftovers | `texture`, `shader_library`, `particles`, `level` are not path-like; they need family-specific generators |

### Levels: the quilt naming schema (`modules/<env>/...`)

`lua/dungeon/quilt_builder.lua` decodes the level names:

```lua
name:match("^%w+_quilt_(%w+)__([^_]+)_([^_]+)_([^_]+)_([^_]+)__(.*)$")
local w = #u    -- quilt width  in cells
local h = #r    -- quilt height in cells
```

so a quilt name is `<env>_quilt_<shape>__<up>_<right>_<down>_<left>__<variant>`
where the four groups are the **cell rows of the four sides**, each cell being
`x` (wall), `e` (through), `i` (entrance) or `o` (exit), with
`len(up) == len(down) == w` and `len(right) == len(left) == h`.  Observed side
lengths are 1, 2, 3 and 5 cells (never 4).  The variant is `NN`, `NN_<mod>` or
`start_NN` (crypt entrances).

That rule is what makes the sweep work: enumerating the *observed groups* only
(38 codes) finds nothing, because several 1-cell sides (`o`, `i`) never appear
in the resolved corpus.  Enumerating the alphabet under the width/height rule
(`tools/make_level_vocab.py`) immediately produced new pieces such as
`crypt_quilt_smallroom__o_e_i_e__01`.

```bash
python3 tools/make_level_vocab.py          # lvl_env/sub/shape/edge/nn/mod vocab files
./target/release/hashcracker crack --gpu \
  --targets data/vocab/targets_level.txt \
  --list a=data/vocab/lvl_env.txt  --list b=data/vocab/lvl_sub.txt \
  --list s=data/vocab/lvl_shape.txt --list e=data/vocab/lvl_edge.txt \
  --list n=data/vocab/lvl_nn.txt   --list m=data/vocab/lvl_mod.txt \
  --pattern 'modules/d01_%a/%b/%a_quilt_%s__%e__%n' \
  --pattern 'modules/d01_%a/%b/%a_quilt_%s__%e__%n_%m' \
  --matches ../Data/matches.tsv
```

Level bodies are compiled modules with **no embedded names** (checked with
`generators/level_body_strings.py`), and the module `package` blobs list dependency
**hashes only**, hash-sorted and not name-sorted (`generators/pkg_order_check.py`), so they
give no alphabetical bracketing either - the grammar is the only lever.

## Results

All hits accumulate in **`../Data/matches.tsv`** (append + dedup). To fold them into the
catalogue, merge that TSV into `../Data/resource_name_overlay.json`
(which `list_game_bundles.py` loads automatically):

```bash
python3 - <<'EOF'
import json, pathlib
p = pathlib.Path('../Data/resource_name_overlay.json')
ov = json.loads(p.read_text())
for line in pathlib.Path('../Data/matches.tsv').read_text().splitlines():
    if '\t' in line:
        h, n = line.split('\t', 1); ov[h] = n
p.write_text(json.dumps(ov, indent=2, sort_keys=True))
EOF
```

So far it has recovered **90 resource names** the Python pass missed
(e.g. `equipment/warrior/set_01..09`, `decals/sand_0N`, `menu/shop/*`,
`effects/hit_*`, `core/rendering/util`, `characters/gib_generic/gibs_diff`).

## License

GPL-3.0-or-later (see repo root `LICENSE`).
