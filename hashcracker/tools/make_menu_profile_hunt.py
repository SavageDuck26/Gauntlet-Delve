#!/usr/bin/env python3
"""The colosseum profile family, per character.

`characters/avatar_necromagus/animation/colosseum_profile` and its `_alt1`
sibling were the only two members of this family the catalogue held, and the
alt1 name is the one the union with the GPU box's log recovered on 2026-10-23.
Every hero should have the pair - colosseum mode draws each character's own
portrait clip - so this builds the two inputs that reach it.

WHY TWO FILES, AND WHY THE SEEDS MATTER.  `mutate` PINS the candidate's own
directory (src/main.rs: the `dir` half of every emitted name is the seed's, never
a slot), so a name can only ever be mutated *inside its own directory*.  Seeding
it with the same leaves under every avatar directory is therefore what turns it
into a per-character transfer - the directory is chosen by which seed is being
edited.

    work/menu_profile/seeds.txt     one full name per (avatar dir, family leaf)
    work/menu_profile/tokens.txt    the token pool mutate substitutes, which must
                                    carry `alt0..alt9` or `_alt2` is unreachable
                                    (mutate replaces a whole token, so the `_`
                                    before the number is always kept)

The corpus also spells the same concept differently per entity
(`charselect_` vs `character_select_`, `pos02_var1` vs `pos02_var_01`, and
necromagus' directory is `animation/`, singular, where every other avatar uses
`animations/`), and the glued forms (`colosseum_profile2`) are ones `mutate`
structurally cannot reach - it substitutes a token, so the separator survives.
Those come from the variants file: `tools/anim_shared_vocab.py`'s cross-entity
transfer restricted to this family, because the general tool emits ~1e8
candidates across 452 concepts and every entity - that is the animation
battery's job, not this hunt's.

    python3 tools/make_menu_profile_hunt.py [--out DIR]
"""
import argparse
import csv
import json
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
HC = HERE.parent
DIG = HC.parent / "Data"
CATALOGUE = DIG / "bundle_manifest" / "04_bundle_resources.csv"
REFS = HC / "work" / "refs_animation.json"
OUT = HC / "work" / "menu_profile"

# the family: the portrait clip and its `_altN` brothers
CONCEPTS = ["colosseum_profile", "colosseum_profile_alt"]
# every menu/selection clip an avatar can wear - the leaves mutate seeds with
FAMILY = re.compile(r"colosseum_profile|profile$|character_select|charselect")

# the spelling conventions observed in the shipped corpus
NUMS = [str(i) for i in range(1, 21)] + [f"{i:02d}" for i in range(1, 21)]
TAILS = ["default", "normal", "idle", "loop", "start", "init", "end", "exit",
         "alt", "var", "b", "c", "a"]
SUFS = ["_01", "_02", "_alt1", "_alt_01"]


def variants(concept: str) -> set[str]:
    v = {concept}
    for t in TAILS:
        v.add(f"{concept}_{t}")
    for n in NUMS:
        v |= {f"{concept}_{n}", f"{concept}{n}", f"{concept}_alt{n}",
              f"{concept}_alt_{n}"}
    for s in SUFS:
        v.add(concept + s)
    parts = concept.split("_")
    if len(parts) >= 2:                       # `profile_colosseum` beside it
        v.add("_".join(parts[::-1]))
    return v


def unit_of(path: str) -> str:
    """`characters/x/anything` -> `characters/x`; else the path's own directory."""
    p = path.split("/")
    return "/".join(p[:2]) if p and p[0] == "characters" else "/".join(p[:-1])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    rows = list(csv.DictReader(CATALOGUE.open(newline="", encoding="utf-8",
                                              errors="replace")))
    anim = [r for r in rows if r["type"] == "animation"]
    named = [r["name"] for r in anim if r["name"]]
    unresolved = [r["name_hash"].lower() for r in anim if not r["name"]]

    # every avatar animation directory, both spellings (necromagus ships
    # `animation/`, everyone else `animations/`)
    bases = sorted({n.rsplit("/", 2)[0] for n in named
                    if n.startswith("characters/avatar") and "animat" in n})
    dirs = [f"{b}/{t}" for b in bases for t in ("animations", "animation")]

    leaves = sorted({n.rsplit("/", 1)[1] for n in named
                     if n.startswith("characters/avatar") and "animat" in n
                     and FAMILY.search(n)})
    seeds = [f"{d}/{l}" for d in dirs for l in leaves]
    (out / "seeds.txt").write_text("\n".join(seeds) + "\n")

    # the token pool: mutate substitutes a whole token, so `alt2` has to be a
    # token here or `colosseum_profile_alt2` is unreachable.
    tokens = ["alt"] + [f"alt{i}" for i in range(0, 10)] + \
             [f"alt_{i:02d}" for i in range(0, 10)] + \
             [f"{i:02d}" for i in range(1, 10)] + \
             ["profile", "profiles", "colosseum", "select", "charselect",
              "character", "character_select", "menu", "hero", "portrait",
              "icon", "loadout", "lobby", "pos", "var", "default", "idle",
              "loop", "start", "end", "init", "windup", "direction",
              "directional", "turnup", "turndown", "turnleft", "turnright",
              "up", "down", "left", "right", "directional_up",
              "directional_down", "directional_left", "directional_right"]
    tokens += [f"pos{i:02d}" for i in range(1, 6)]
    tokens += [f"var{i:02d}" for i in range(1, 5)] + [f"var{i}" for i in range(1, 5)]
    anim_tok = HC / "data" / "vocab" / "anim_tokens_big.txt"
    if anim_tok.exists():
        tokens += [l.strip() for l in anim_tok.read_text().splitlines() if l.strip()]
    seen: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.append(t)
    (out / "tokens.txt").write_text("\n".join(seen) + "\n")

    # the cross-entity spelling variants, restricted to this family
    refs = json.loads(REFS.read_text()) if REFS.exists() else {}
    units = sorted({unit_of(r) for h in set(unresolved)
                    for r in refs.get(h, []) + refs.get(h.upper(), [])})
    ents = sorted(set(units) |
                  {n.rsplit("/", 2)[0] for n in named if n.startswith("characters/")})
    var: set[str] = set(leaves)
    for c in CONCEPTS:
        var |= variants(c)
    cands = sorted({f"{e}/{t}/{v}" for e in ents
                    for t in ("animations", "animation") for v in var})
    (out / "variants.txt").write_text("\n".join(cands) + "\n")

    print(f"avatar animation dirs : {len(dirs)}")
    print(f"family leaves         : {len(leaves)}")
    print(f"entities (all types)  : {len(ents)}")
    print(f"seeds.txt             : {len(seeds):,} names  (mutate, dir pinned per seed)")
    print(f"tokens.txt            : {len(seen):,} tokens")
    print(f"variants.txt          : {len(cands):,} names  (cross-entity spellings)")
    print(f"-> {out}")


if __name__ == "__main__":
    main()
