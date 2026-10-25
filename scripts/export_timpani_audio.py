#!/usr/bin/env python3
"""
Dump every sound in every .timpani_bank to MP3, into the export tree.

The bank format and the two layouts are in resource_tools/timpani_tools.py
(FINDINGS 71).  This tool turns those sounds into something you can just play:

    <export>/view/mp3/timpani/<resource path>/<NNN>[_<id>].mp3
    <export>/view/mp3/timpani/_unresolved/<hash>/<NNN>.mp3
    <export>/view/mp3/timpani/_manifest.tsv      one row per sound

A named bank keeps its resource path (`audio/enemy_ghost`), so the tree mirrors the
export; an unnamed one is filed under `_unresolved/<hash>` like convert_export.py's
trees.  Vorbis sounds go to ffmpeg as an Ogg stream on stdin, PCM as raw samples
(s16le/s24le/s32le/u8 chosen from the WAVEFORMATEX); no temp files, one ffmpeg per
sound, `--jobs` of them at a time.

Resumable: an MP3 that already exists and is non-empty is left alone.  Measured
encoder padding means an MP3 is ~30-40 ms longer than the header's frame count, so
compare durations only to that tolerance.

Usage:
  python3 export_timpani_audio.py                      # every bank in the export
  python3 export_timpani_audio.py --jobs 12 --q 2
  python3 export_timpani_audio.py --only heroes_elf --limit 20
  python3 export_timpani_audio.py --dedupe             # one MP3 per distinct blob
"""

from __future__ import annotations
import argparse
import concurrent.futures as futures
import csv
import hashlib
import pathlib
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from resource_tools.timpani_tools import (read_bank, sound_audio, ogg_pages,  # noqa: E402
                                          stitch_vorbis, index_pages, BankError)

DEFAULT_EXPORT = pathlib.Path.home() / "Documents" / "Coding" / "Gauntlet-Export"
GAME_CONTENTS = (pathlib.Path.home() / ".local/share/Steam/steamapps/common"
                 / "Gauntlet" / "contents")
CATALOGUE = (HERE.parent / "Data" / "bundle_manifest" / "04_bundle_resources.csv")
PCM_FORMATS = {8: "u8", 16: "s16le", 24: "s24le", 32: "s32le"}


def bundle_streams() -> Dict[str, pathlib.Path]:
    """bank resource name -> its bundle's `.stream` (the voice stream sidecar)."""
    out: Dict[str, pathlib.Path] = {}
    if not CATALOGUE.exists():
        return out
    with CATALOGUE.open(newline="", encoding="utf-8", errors="replace") as fh:
        for r in csv.DictReader(fh):
            if r.get("type") != "timpani_bank":
                continue
            p = GAME_CONTENTS / f"{r['bundle']}.stream"
            if not p.exists():
                continue
            if r.get("name"):
                out[r["name"]] = p          # keyed by resource path for named banks
            out[r["name_hash"]] = p          # and by hash for the unresolved ones
    return out


def prepare(audio: bytes, sound: Dict[str, Any], stream: Optional[bytes],
            do_stitch: bool, stream_pages: Optional[Dict[int, List[Dict[str, int]]]] = None
            ) -> Tuple[bytes, bool, bool]:
    """(audio, was_truncated, was_stitched).  A Vorbis sound >32 KiB ships as a
    32,768-byte head whose last page has EOS clear; the rest is in the .stream."""
    if sound["codec"] != "vorbis":
        return audio, False, False
    pages = ogg_pages(audio)
    truncated = len(audio) == 32768 or (bool(pages) and not pages[-1]["eos"])
    if not truncated or not do_stitch or stream is None:
        return audio, truncated, False
    full = stitch_vorbis(audio, stream, stream_pages)
    return full, True, len(full) > len(audio)


def bank_files(export: pathlib.Path, only: Optional[str]) -> List[Tuple[pathlib.Path, str, str]]:
    """(path, resource label, relative output dir) for every bank in the export."""
    out: List[Tuple[pathlib.Path, str, str]] = []
    named = export / "named"
    for p in sorted((named / "audio").glob("*.timpani_bank")):
        label = f"audio/{p.stem}"
        if only and only not in label:
            continue
        out.append((p, label, label))
    for p in sorted((export / "unresolved" / "timpani_bank").glob("*.timpani_bank")):
        label = p.stem
        if only and only not in label:
            continue
        out.append((p, label, f"_unresolved/{label}"))
    return out


def encode(data: bytes, sound: Dict[str, Any], dst: pathlib.Path, q: str) -> Tuple[bool, str]:
    """One sound -> one MP3, audio piped in so nothing touches the disk twice."""
    if sound["codec"] == "pcm":
        fmt = PCM_FORMATS.get(sound["bits_per_sample"])
        if fmt is None:
            return False, f"unknown PCM width {sound['bits_per_sample']}"
        cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-f", fmt,
               "-ar", str(sound["sample_rate"]), "-ac", str(sound["channels"]),
               "-i", "pipe:0"]
    else:
        cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-f", "ogg", "-i", "pipe:0"]
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd += ["-codec:a", "libmp3lame", "-q:a", q, "-y", str(dst)]
    r = subprocess.run(cmd, input=data, capture_output=True)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        return False, (r.stderr.decode(errors="replace").strip().splitlines() or [""])[-1][:160]
    return True, ""


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", default=str(DEFAULT_EXPORT))
    ap.add_argument("--out", default="view/mp3/timpani", help="subdir of the export")
    ap.add_argument("--jobs", type=int, default=8, help="parallel ffmpeg (default 8)")
    ap.add_argument("--q", default="4", help="libmp3lame -q:a (default 4, ~128-165 kbps)")
    ap.add_argument("--only", help="substring filter on the bank name")
    ap.add_argument("--limit", type=int, help="stop after N sounds (smoke test)")
    ap.add_argument("--no-stitch", action="store_true",
                    help="do not complete truncated sounds from the bundle .stream")
    ap.add_argument("--force", action="store_true", help="re-encode even if the mp3 exists")
    ap.add_argument("--dedupe", action="store_true",
                    help="write one MP3 per distinct audio blob (the heroes_* banks "
                         "repeat their 7 sections verbatim)")
    args = ap.parse_args(argv)

    export = pathlib.Path(args.export).expanduser()
    root = export / args.out
    banks = bank_files(export, args.only)
    if not banks:
        print(f"no banks found under {export}", file=sys.stderr)
        return 1

    lock = threading.Lock()
    rows: List[List[Any]] = []
    written = skipped = failed = 0
    deduped = stitched = truncated = 0
    todo: List[Tuple[Any, ...]] = []
    streams = bundle_streams()
    print(f"{len(banks)} bank(s) -> {root}  ({len(streams)} with a .stream sidecar)",
          flush=True)

    def mkrow(label: str, s: Dict[str, Any], trunc: bool, stitch: bool,
              mp3: str, nbytes: int, note: str) -> List[Any]:
        return [label, s["index"], s.get("section", 0), s.get("id") or "",
                s["codec"], s["channels"], s["sample_rate"], s["frames"],
                round(s["frames"] / s["sample_rate"], 4), s["offset"], s["size"],
                int(trunc), int(stitch), mp3, nbytes, note]

    for path, label, outdir in banks:
        data = path.read_bytes()
        try:
            bank = read_bank(data)
        except BankError as exc:
            print(f"  FAIL {label}: {exc}", flush=True)
            failed += 1
            continue
        sp = streams.get(label)
        stream = sp.read_bytes() if sp else None
        stream_pages = index_pages(stream) if stream else None
        seen: Dict[str, str] = {}
        n_trunc = 0
        for s in bank["sounds"]:
            if args.limit and written + len(todo) >= args.limit:
                break
            tag = f"{s['index']:04d}" + (f"_{s['id']}" if s.get("id") else "")
            raw = sound_audio(data, s)
            audio, trunc, did_stitch = prepare(raw, s, stream, not args.no_stitch,
                                               stream_pages)
            truncated += trunc
            stitched += did_stitch
            n_trunc += trunc
            digest = hashlib.md5(audio).hexdigest()
            dst = root / outdir / f"{tag}.mp3"
            if args.dedupe and digest in seen:
                deduped += 1
                with lock:
                    rows.append(mkrow(label, s, trunc, did_stitch, "", 0,
                                      f"duplicate of {seen[digest]}"))
                continue
            seen[digest] = dst.name
            if dst.exists() and dst.stat().st_size > 0 and not args.force:
                skipped += 1
                with lock:
                    rows.append(mkrow(label, s, trunc, did_stitch,
                                      str(dst.relative_to(export)),
                                      dst.stat().st_size, "existing"))
                continue
            todo.append((audio, s, dst, label, trunc, did_stitch))
        print(f"  {label:26s} {bank['count']:5d} sounds  {bank['layout']:16s} "
              f"{bank['codecs']}"
              + (f"  truncated {n_trunc} (stream {'yes' if stream else 'NO'})" if n_trunc else ""),
              flush=True)

    print(f"\nencoding {len(todo):,} sound(s) with {args.jobs} ffmpeg worker(s) ...", flush=True)

    def work(item: Tuple[Any, ...]) -> Tuple[str, str, Dict[str, Any], pathlib.Path,
                                              str, bool, bool]:
        audio, s, dst, label, trunc, did_stitch = item
        ok, err = encode(audio, s, dst, args.q)
        return ("ok" if ok else "fail", err, s, dst, label, trunc, did_stitch)

    done = 0
    with futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for status, err, s, dst, label, trunc, did_stitch in pool.map(work, todo):
            done += 1
            if status == "ok":
                written += 1
            else:
                failed += 1
                print(f"  encode failed {dst.name}: {err}", flush=True)
            with lock:
                rows.append(mkrow(label, s, trunc, did_stitch,
                                  str(dst.relative_to(export)),
                                  dst.stat().st_size if dst.exists() else 0, err))
            if done % 500 == 0:
                print(f"  ... {done:,}/{len(todo):,}", flush=True)

    man = root / "_manifest.tsv"
    man.parent.mkdir(parents=True, exist_ok=True)
    with man.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["bank", "index", "section", "id", "codec", "channels", "sample_rate",
                    "frames", "duration_s", "offset", "size", "truncated", "stitched",
                    "mp3", "mp3_bytes", "note"])
        w.writerows(rows)
    total = sum(r[14] for r in rows if isinstance(r[14], int))
    print(f"\nwritten {written:,}  existing {skipped:,}  deduped {deduped:,}  failed {failed:,}")
    print(f"truncated heads: {truncated:,}  completed from .stream: {stitched:,}")
    print(f"manifest: {man}  ({len(rows):,} rows)")
    print(f"tree:     {root}  ({total / 1048576:.1f} MB of mp3)")
    return 1 if failed and not written else 0


if __name__ == "__main__":
    sys.exit(main())
