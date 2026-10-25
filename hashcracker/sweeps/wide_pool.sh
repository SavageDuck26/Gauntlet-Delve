#!/usr/bin/env bash
# The "pool nets", repaired.
#
# tools/gpu_hour.sh draws its words from data/vocab/g_pool.txt, which is the
# 9,035-form STRINGS pool (strings_pool_slugs.txt - head lines are
# `12lowerpricesatmerchant`, `1increaseddamagevsliches`).  Benchmarked against the
# resolved corpus on the box (2026-10-25, 04_bundle_resources.csv) that vocabulary
# is the wrong one:
#
#   shape                                rebuilt/corpus        cost    verdict
#   anim dir|slug_pool^2|animtok          49/1756 =  2.8%    3.2e12   gpu_hour.sh net 2 - 28 min for 2.8%
#   tex  dir|slug_pool^2|channel           6/4113 =  0.1%    2.2e12   gpu_hour.sh net 1 - dead: `lava`
#                                                                     and `geyser` are not in the pool,
#                                                                     so props/d01_lava/lava_geyser_diff
#                                                                     (its own header's example) is unreachable
#   anim dir|tokens_big|animtok          638/1756 = 36.3%    3.1e9    <- the repair, ~2 s
#   anim dir|tokens_big|animtok^2        694/1756 = 39.5%    1.2e12   ~11 min
#   tex  dir|tokens_big|texsuf           499/4113 = 12.1%    2.2e9    ~2 s
#   tex  dir|tokens_big^2                850/4113 = 20.7%    2.5e12   ~22 min
#
# tokens_big.txt is the 80,000-token list mined from names/lua_strings/events/
# bundle_words/recovered names/the Stingray docs (tools/make_tokens_big.py) - the
# same list `mutate` already uses.
#
# EVERY shape runs its own control first (FINDINGS 53.3, 55.4): a known resolved
# name of that exact shape, cracked with one-word lists and a one-hash target
# file.  A shape that cannot rebuild a name we already hold proves nothing when
# it returns 0 - that is how the 9,035-pool nets and the 60.16 probe both lied.
#
#   tmux new -s widepool -d 'bash ~/wide_pool.sh'     log -> ~/wide_pool.log
set -u
cd "$HOME/Gauntlet-RE/hashcracker" || exit 1
V=data/vocab
W="$PWD/work/wide_pool"
STATUS="$W/status.log"
CTL=/tmp/wide_pool_ctl.tsv
mkdir -p "$W"
H=tools/hc.sh

# control <label> <hash> <dir> <a> <b> [c] - one-word lists, one target, expect MATCH
control() {
  label=$1; h=$2; d=$3; a=$4; b=$5; c=${6:-}
  printf '%s\n' "$h"  > "$W/ctl.targets"
  printf '%s\n' "$d"  > "$W/ctl_d.txt"
  printf '%s\n' "$a"  > "$W/ctl_a.txt"
  printf '%s\n' "$b"  > "$W/ctl_b.txt"
  rm -f "$CTL"
  if [ -n "$c" ]; then
    printf '%s\n' "$c" > "$W/ctl_c.txt"
    pat='%d/%a_%b_%c'
    $H crack --gpu --targets "$W/ctl.targets" --list d="$W/ctl_d.txt" \
      --list a="$W/ctl_a.txt" --list b="$W/ctl_b.txt" --list c="$W/ctl_c.txt" \
      --pattern "$pat" --matches "$CTL" >/dev/null 2>&1
  else
    pat='%d/%a_%b'
    $H crack --gpu --targets "$W/ctl.targets" --list d="$W/ctl_d.txt" \
      --list a="$W/ctl_a.txt" --list b="$W/ctl_b.txt" \
      --pattern "$pat" --matches "$CTL" >/dev/null 2>&1
  fi
  if [ -s "$CTL" ]; then echo "  CONTROL OK   $label" >> "$STATUS"
  else                     echo "  CONTROL FAIL $label  $h  $d / $a / $b / ${c:--}" >> "$STATUS"; fi
}

{
  echo "=== wide_pool start $(date -Is)  matches $(wc -l < ../Data/matches.tsv) ==="
  echo "--- controls ---"
  control "anim dir|tokens_big|animtok" 0430ab54a119fd8c characters/boss_mummy/animations chestburst exit
  control "anim dir|animtok|tokens_big" 636832a2275366cf characters/necromancer/animations ability icebeam
  control "anim dir|tokens_big|animtok^2" 001eedf767b83ba8 characters/skeleton_warrior/animation block offset 02
  control "tex  dir|tokens_big|texsuf"  0bd4d57573a9b8ee decals dirt 02
  control "tex  dir|tokens_big^2"       0b92356f0d6647a0 effects/textures alpha leaf

  echo "--- sweeps (cheapest first) ---"
  r=$($H crack --gpu --targets $V/targets_animation.txt \
        --list d=$V/g_animdirs.txt --list a=$V/tokens_big.txt --list b=$V/g_animtok.txt \
        --pattern '%d/%a_%b' --matches ../Data/matches.tsv 2>&1 | grep -oP 'new matches  : \K[0-9]+' | tail -1)
  echo "  anim dir|tokens_big|animtok       3.1e9   +${r:-0}" >> "$STATUS"

  r=$($H crack --gpu --targets $V/targets_animation.txt \
        --list d=$V/g_animdirs.txt --list a=$V/g_animtok.txt --list b=$V/tokens_big.txt \
        --pattern '%d/%a_%b' --matches ../Data/matches.tsv 2>&1 | grep -oP 'new matches  : \K[0-9]+' | tail -1)
  echo "  anim dir|animtok|tokens_big       3.1e9   +${r:-0}" >> "$STATUS"

  r=$($H crack --gpu --targets $V/targets_texture.txt \
        --list d=$V/g_texdirs.txt --list a=$V/tokens_big.txt --list b=$V/g_texsufs.txt \
        --pattern '%d/%a_%b' --matches ../Data/matches.tsv 2>&1 | grep -oP 'new matches  : \K[0-9]+' | tail -1)
  echo "  tex  dir|tokens_big|texsuf        2.2e9   +${r:-0}" >> "$STATUS"

  r=$($H crack --gpu --targets $V/targets_animation.txt \
        --list d=$V/g_animdirs.txt --list a=$V/tokens_big.txt \
        --list b=$V/g_animtok.txt --list c=$V/g_animtok.txt \
        --pattern '%d/%a_%b_%c' --matches ../Data/matches.tsv 2>&1 | grep -oP 'new matches  : \K[0-9]+' | tail -1)
  echo "  anim dir|tokens_big|animtok^2     1.2e12  +${r:-0}" >> "$STATUS"

  r=$($H crack --gpu --targets $V/targets_texture.txt \
        --list d=$V/g_texdirs.txt --list a=$V/tokens_big.txt --list b=$V/tokens_big.txt \
        --pattern '%d/%a_%b' --matches ../Data/matches.tsv 2>&1 | grep -oP 'new matches  : \K[0-9]+' | tail -1)
  echo "  tex  dir|tokens_big^2             2.5e12  +${r:-0}" >> "$STATUS"

  python3 tools/merge_matches.py .. >> "$STATUS" 2>&1
  (cd ../scripts && python3 list_game_bundles.py --only resources >> "$STATUS" 2>&1)
  python3 tools/build_targets.py >> "$STATUS" 2>&1
  echo "=== wide_pool done $(date -Is)  matches $(wc -l < ../Data/matches.tsv) ==="
} >> "$STATUS" 2>&1

cp "$STATUS" "$HOME/wide_pool.log"
