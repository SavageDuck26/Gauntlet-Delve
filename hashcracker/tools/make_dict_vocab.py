#!/usr/bin/env python3
"""
The system English dictionary as a sweep vocabulary.

`make_tokens_big.py` folds the dictionary into the mixed `tokens_big` pool, but
some nets want it *alone* - most importantly the `dir/%a_%b` "two dictionary
words" net, whose whole point is that neither word is a mined corpus token.
`warrior_ultimate_improvising` and the `effects/textures/additive_*` family came
out of exactly that shape, so it deserves a first-class list.

Sources, first that exists wins per file; all are unioned when present:
    /usr/share/dict/american-english
    /usr/share/dict/british-english
    /usr/share/dict/words

    python3 tools/make_dict_vocab.py [--out FILE] [--min-len N] [--max-len N]

A box with no system dictionary simply produces an empty list and the nets that
use it are skipped - never an error.
"""
from __future__ import annotations

import argparse
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
HC = HERE.parent
VOCAB = HC / "data" / "vocab"

SYS_DICTS = [
    pathlib.Path("/usr/share/dict/american-english"),
    pathlib.Path("/usr/share/dict/british-english"),
    pathlib.Path("/usr/share/dict/words"),
]
WORD = re.compile(r"[a-z]{2,}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(VOCAB / "dict_words.txt"))
    ap.add_argument("--min-len", type=int, default=2)
    ap.add_argument("--max-len", type=int, default=40)
    args = ap.parse_args()

    words: set[str] = set()
    used: list[str] = []
    for p in SYS_DICTS:
        if p.is_file():
            ws = {w for w in (ln.strip().lower() for ln in
                              p.read_text(errors="replace").splitlines())
                  if WORD.fullmatch(w)}
            if ws:
                words |= ws
                used.append(f"{p.name} ({len(ws)})")

    keep = sorted(w for w in words
                  if args.min_len <= len(w) <= args.max_len)
    pathlib.Path(args.out).write_text("\n".join(keep) + "\n")
    print(f"dicts: {'; '.join(used) if used else 'NONE FOUND'}")
    print(f"words {len(words):,}  ->  kept {len(keep):,}  ->  {args.out}")


if __name__ == "__main__":
    main()
