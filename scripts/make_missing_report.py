#!/usr/bin/env python3
"""
The missing view, grouped by bundle and type: `bundle_manifest/11_missing_by_bundle.tsv`.

`10_unresolved_master.tsv` lists every unresolved resource one row per hash; this is the
same set *grouped*, so the question "which bundle is still carrying holes, of which type,
and which hashes are they" is one grep away:

    package                     bundle            type          rows  hashes  bytes
    modules/d01_crypt/resources 0164ad48615ba9ed  texture         12       9  123456
    ... and the hashes themselves in the last column, space separated.

`--by-hash` writes the flat counterpart instead,
`bundle_manifest/13_missing_by_hash.tsv`: two columns, `hash<TAB>under`, sorted by
package and then by hash - one row per (hash, package) placement. That is the shape for
"I have a hash, where does it live" (and for reading a bundle's remaining holes straight
down the file): a hash can be under several bundles (the three `core/rendering/*` shader
libraries share most of their holes) and a hash listed twice inside one bundle appears once.

A row counts as missing exactly the way the sweeps count it - the catalogue's `name`
column is empty *and* `resource_name_overlay.json` has no name for the hash - which is the
same rule as `../hashcracker/tools/build_targets.py`, so the totals here
agree with the score line (2,092 rows / 900 hashes at the time of writing; `08_progress.txt`
carries the live headline).

    python3 make_missing_report.py            # -> bundle_manifest/11_missing_by_bundle.tsv
    python3 make_missing_report.py --stdout   # print instead

`make_progress_report.py` calls `write_missing_by_bundle()` too, so every progress run
refreshes this file alongside `08_progress.txt`.
"""
import argparse
import collections
import csv
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
MANIFEST = HERE.parent / "Data" / "bundle_manifest"
CATALOGUE = MANIFEST / "04_bundle_resources.csv"
OVERLAY = HERE.parent / "Data" / "resource_name_overlay.json"
OUT = MANIFEST / "11_missing_by_bundle.tsv"
HEADER = ["package", "bundle", "type", "missing_rows", "missing_hashes", "bytes", "hashes"]
# the flat counterpart: one row per (missing hash, what it is under)
OUT_BY_HASH = MANIFEST / "13_missing_by_hash.tsv"
HEADER_BY_HASH = ["hash", "under"]


def missing_rows():
    """Every catalogue row with no name, as dicts (catalogue + overlay rule)."""
    overlay = json.loads(OVERLAY.read_text()) if OVERLAY.exists() else {}
    with CATALOGUE.open(newline="", encoding="utf-8", errors="replace") as fh:
        for r in csv.DictReader(fh):
            h = (r.get("name_hash") or "").strip().lower()
            if not h:
                continue
            if (r.get("name") or "").strip() or h in overlay:
                continue
            yield {
                "package": r.get("package_path") or "",
                "bundle": r.get("bundle") or "",
                "type": r.get("type") or "",
                "hash": h,
                "size": int(r.get("body_size") or 0),
            }


def grouped():
    """(package, bundle, type) -> rows, distinct hashes (by size desc), total bytes."""
    out = collections.defaultdict(lambda: {"rows": 0, "hashes": {}, "bytes": 0})
    for r in missing_rows():
        g = out[(r["package"], r["bundle"], r["type"])]
        g["rows"] += 1
        g["bytes"] += r["size"]
        g["hashes"][r["hash"]] = max(g["hashes"].get(r["hash"], 0), r["size"])
    return out


def write_missing_by_bundle(path=OUT, stream=None):
    """Write the grouped view; returns (groups, rows, hashes)."""
    groups = grouped()
    rows = sum(g["rows"] for g in groups.values())
    hashes = len({h for g in groups.values() for h in g["hashes"]})
    out = stream or path.open("w", newline="", encoding="utf-8")
    try:
        w = csv.writer(out, delimiter="\t", lineterminator="\n")
        w.writerow(HEADER)
        for (package, bundle, type_), g in sorted(groups.items()):
            order = sorted(g["hashes"].items(), key=lambda kv: (-kv[1], kv[0]))
            w.writerow([package, bundle, type_, g["rows"], len(g["hashes"]), g["bytes"],
                        " ".join(h for h, _ in order)])
    finally:
        if stream is None:
            out.close()
    return len(groups), rows, hashes


def write_missing_by_hash(path=OUT_BY_HASH, stream=None):
    """Flat lookup: one row per (missing hash, the container it is under).

    `under` is the *package path* - the readable name of the bundle the resource
    ships in - because that is the answer to "where does this thing live", and
    the question "what is it" is a different file's (`10_unresolved_master.tsv`
    carries the type, the size and the referrer counts one row per hash, and
    `11_missing_by_bundle.tsv` groups the same set by package + bundle + type).

    One hash can be under several bundles, which is the point of a flat view:
    `core/rendering/renderer`, `core/rendering/mobile_renderer` and
    `core/rendering/emulate_renderer` share most of their shader_library holes,
    so a hash recovered for one is recovered for all three.  Duplicate rows
    (same hash, same package, listed twice inside one bundle) collapse.

    Ordered alphabetically by `under`, then by hash, so every bundle's holes sit
    together and reading down the file is reading the work list per bundle.

    Returns (rows, distinct hashes).
    """
    pairs = sorted({(r["package"], r["hash"]) for r in missing_rows()})
    out = stream or path.open("w", newline="", encoding="utf-8")
    try:
        w = csv.writer(out, delimiter="\t", lineterminator="\n")
        w.writerow(HEADER_BY_HASH)
        for package, h in pairs:          # alphabetical by package, then by hash
            w.writerow([h, package])
    finally:
        if stream is None:
            out.close()
    return len(pairs), len({h for _, h in pairs})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument("--by-hash", action="store_true",
                    help="write the flat hash -> under view instead (13_missing_by_hash.tsv)")
    args = ap.parse_args()
    import sys
    if args.by_hash:
        rows, hashes = write_missing_by_hash(stream=sys.stdout if args.stdout else None)
        print(f"{rows} (hash, package) rows  {hashes} distinct hashes  -> {OUT_BY_HASH}",
              file=sys.stderr)
        return
    if args.stdout:
        n, rows, hashes = write_missing_by_bundle(stream=sys.stdout)
    else:
        n, rows, hashes = write_missing_by_bundle()
    print(f"{n} (package, bundle, type) groups  {rows} missing rows  {hashes} distinct hashes"
          f"  -> {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
