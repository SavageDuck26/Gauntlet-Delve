#!/usr/bin/env python3
"""
Stingray .timpani_bank (Timpani audio bank) resource tools.

A bank is a container of sounds.  Timpani is Bitsquid's audio system; a bank holds
the audio for one context (`audio/enemy_skeleton`, `audio/music`, `audio/game_base`)
and the engine triggers *events* into it by hash.

LAYOUT - every field below is measured on the shipped banks, not inferred; the
arithmetic confirming each one is recorded in FINDINGS 71.

  u64   sound count                                     at 0x00
  record[sound count], 24 bytes each                    at 0x08
        u64  sound id            (the hash an event resolves through)
        u32  offset              absolute, from the start of the bank body
        u32  size                bytes of the payload at that offset
        u64  unknown             nonzero for 495 of 1,254 sounds: music 13/13 and
                                 game_base 482/510, so it correlates with
                                 streaming - but the mapping into the bundle's
                                 `.stream` sidecar is NOT verified (see OPEN)
  payloads tile the body exactly: min(offset) == 8 + 24*count and
  max(offset + size) == body length, with no gaps but 2-byte alignment pads.

Each payload is a 68-byte sound header followed by the audio:

  u32  0x00  68 (= 0x44) - the offset the audio data starts at, i.e. header size
  u32  0x04  data length  (payload size - 68)
  u32  0x08  sample frames (per channel; verified against ffprobe on both codecs)
  ...  0x0c-0x2c  zero in every sound seen (unknown)
  WAVEFORMATEX  0x30, 18 bytes:
        u16 wFormatTag      0x0001 = PCM, 0x566f = Vorbis (bytes 'o','V')
        u16 nChannels
        u32 nSamplesPerSec
        u32 nAvgBytesPerSec
        u16 nBlockAlign
        u16 wBitsPerSample
  0x44  the audio:
        Vorbis - a raw Ogg stream, starting `OggS` (no `.ugg` 16-byte wrapper;
                 the .ugg resources are separate files)
        PCM    - raw samples (s16le on every PCM sound seen here)

  The duration is the control on that header read: menu sound 4 says 152,709
  frames at 48,000 Hz - ffprobe reports 3.181437 s (152709/48000 = 3.18144);
  menu sound 0 says 100,688 frames at 44,100 Hz - ffprobe reports 2.283175 s
  (100688/44100 = 2.28319).

OPEN
  * the five `heroes_*` banks use a second record layout this tool cannot read
    yet.  They *do* hold 68-byte sound headers (731 to 1,142 each), so the
    payload format is the same - it is the table that differs.
  * streaming: where a payload continues inside `<bundle>.stream` is unverified,
    so the 4th record field is reported but never used.

Usage:
  python3 timpani_tools.py info    <file.timpani_bank>
  python3 timpani_tools.py list    <file.timpani_bank> [--json]
  python3 timpani_tools.py extract <file.timpani_bank> <outdir> [--limit N]
  python3 timpani_tools.py selftest [--banks DIR]
"""

from __future__ import annotations
import argparse
import json
import re
import pathlib
import struct
import sys
import wave
from typing import Any, Dict, List, Optional

HEADER_SIZE = 0x44           # 68: where the audio starts
RECORD_SIZE = 24
WAVEFORMAT_TAG_PCM = 0x0001
WAVEFORMAT_TAG_VORBIS = 0x566F      # bytes 'o','V' - what the engine compares at +0x30


class BankError(ValueError):
    """The file is not a bank this parser understands."""


def _sound_header(payload: bytes) -> Dict[str, Any]:
    if len(payload) < HEADER_SIZE:
        raise BankError(f"payload shorter than the 68-byte header ({len(payload)})")
    data_off, data_len, frames = struct.unpack_from("<III", payload, 0)
    if data_off != HEADER_SIZE:
        raise BankError(f"header does not start with 68 (got {data_off})")
    tag, channels, rate, bps, align, bits = struct.unpack_from("<HHIIHH", payload, 0x30)
    codec = ("vorbis" if tag == WAVEFORMAT_TAG_VORBIS
             else "pcm" if tag == WAVEFORMAT_TAG_PCM else f"tag{tag:#06x}")
    if codec == "vorbis":       # Vorbis carries only tag/channels/rate; PCM a full WAVEFORMATEX
        bps = bps or 0
        align = align or 0
        bits = bits or 16
    return {
        "header_size": data_off,
        "data_len": data_len,
        "frames": frames,
        "codec": codec,
        "format_tag": tag,
        "channels": channels,
        "sample_rate": rate,
        "avg_bytes_per_sec": bps,
        "block_align": align,
        "bits_per_sample": bits,
        "duration": (frames / rate) if rate else None,
        "data_offset": HEADER_SIZE,
        "has_ogg_magic": payload[HEADER_SIZE:HEADER_SIZE + 4] == b"OggS",
    }


def parse_bank(data: bytes) -> Dict[str, Any]:
    """Parse a bank body into {count, table_size, sounds[], tiling_ok, codecs}."""
    if len(data) < 8:
        raise BankError("file too short")
    count = struct.unpack_from("<Q", data, 0)[0]
    table_end = 8 + count * RECORD_SIZE
    if count == 0 or count > 100_000 or table_end > len(data):
        raise BankError(f"record count {count} does not fit the file (len {len(data)}) - "
                        "this is the heroes_* variant, not yet parsed")
    sounds: List[Dict[str, Any]] = []
    for i in range(count):
        sid, off, size, stream_field = struct.unpack_from("<QIIQ", data, 8 + i * RECORD_SIZE)
        payload = data[off:off + size]
        s: Dict[str, Any] = {"index": i, "id": f"{sid:016x}", "id_int": sid,
                             "offset": off, "size": size, "stream_field": stream_field,
                             "payload_len": len(payload)}
        try:
            s.update(_sound_header(payload))
        except BankError as exc:
            s["error"] = str(exc)
        sounds.append(s)
    # The extents cover the body in offset order: the first starts where the table
    # ends, the last ends at EOF, and neighbours are at most 3 bytes apart (the
    # shipped banks pad each sound to 2-byte alignment - measured, not assumed).
    extents = sorted((s["offset"], s["offset"] + s["size"]) for s in sounds)
    tiling = (extents[0][0] == table_end and extents[-1][1] == len(data)
              and all(extents[i + 1][0] - extents[i][1] in (0, 1, 2, 3)
                      for i in range(len(extents) - 1)))
    return {"count": count, "table_size": table_end, "body_size": len(data),
            "sounds": sounds, "tiling_ok": tiling,
            "codecs": {c: sum(1 for s in sounds if str(s.get("codec")) == c)
                       for c in sorted({str(s.get("codec", "?")) for s in sounds})}}


def valid_header(data: bytes, off: int) -> Optional[Dict[str, Any]]:
    """A strict self-consistency test for a 68-byte sound header at `off`.

    A real header must declare 68, carry a codec tag the engine knows, and - for
    PCM, where the WAVEFORMATEX is filled in - agree with itself:
    `block_align == channels * bits/8`, `avg_bytes_per_sec == rate * block_align`
    and `frames == data_len / block_align`.  That is what makes scanning the body
    for headers safe: a random 0x44 00 00 00 inside Vorbis data fails it.
    """
    if off < 0 or off + HEADER_SIZE > len(data):
        return None
    if data[off:off + 4] != b"\x44\x00\x00\x00":
        return None
    data_len, frames = struct.unpack_from("<II", data, off + 4)
    tag, ch, rate, bps, align, bits = struct.unpack_from("<HHIIHH", data, off + 0x30)
    if ch not in (1, 2, 4, 6, 8) or not (8000 <= rate <= 192000):
        return None
    if tag == WAVEFORMAT_TAG_PCM:
        if bits not in (8, 16, 24, 32) or align != ch * bits // 8:
            return None
        if bps != rate * align or data_len % align or frames != data_len // align:
            return None
    elif tag != WAVEFORMAT_TAG_VORBIS:
        return None
    return _sound_header(data[off:off + HEADER_SIZE])


def scan_bank(data: bytes) -> Dict[str, Any]:
    """Read a bank by walking its sounds, tolerating the sectioned layout.

    The 18 single-section banks chain header -> 68 + data_len -> (<=3 pad) -> header
    straight to EOF.  The sectioned banks (the five `heroes_*` and all 37 unnamed
    ones) repeat a [gap][fixed run of sounds] block **seven times** with the gap
    constant per bank (`heroes_elf` 2,908 bytes between 121-sound runs); those
    banks carry no readable id table, so their sounds are reported without ids.
    """
    start = None
    for off in range(0, min(len(data) - HEADER_SIZE, 40000), 2):
        if valid_header(data, off):
            start = off
            break
    if start is None:
        raise BankError("no valid sound header in the first 40 KB")
    sounds: List[Dict[str, Any]] = []
    sections, gaps, cur, section = [], [], start, 0
    run = 0
    while cur + HEADER_SIZE <= len(data):
        h = valid_header(data, cur)
        if h is None:
            nxt = None
            for cand in range(cur, min(len(data) - HEADER_SIZE, cur + 4_000_000)):
                if valid_header(data, cand):
                    nxt = cand
                    break
            if nxt is None:
                break
            sections.append(run)
            gaps.append(nxt - cur)
            run = 0
            section += 1
            cur = nxt
            continue
        s = {"index": len(sounds), "id": None, "offset": cur,
             "size": HEADER_SIZE + h["data_len"], "section": section,
             "stream_field": 0}
        s.update(h)
        sounds.append(s)
        run += 1
        cur += HEADER_SIZE + h["data_len"]
        pad = 0
        while pad < 4 and not valid_header(data, cur + pad):
            pad += 1
        cur += pad
    sections.append(run)
    # The table before the first sound is one 24-byte slot per sound, and the slot's
    # u64 at +0 is that sound's id - the SAME slot layout as the single-section banks
    # (71.2).  In a sectioned bank the seven sections repeat the same id list in order
    # (heroes_elf: 124 slots = 3 header slots + 121 ids, and 121 sounds per section),
    # so a sound takes `ids[index % per_section]`; measured on all 60 banks.
    slots = max(0, (start - 8) // RECORD_SIZE)
    per_section = sections[0] if sections else len(sounds)
    ids = [struct.unpack_from("<Q", data, 8 + i * RECORD_SIZE)[0]
           for i in range(max(0, slots - per_section), slots)] if per_section else []
    for s in sounds:
        if ids:
            s["id"] = f"{ids[s['index'] % len(ids)]:016x}"
    return {"count": len(sounds), "table_size": start, "body_size": len(data),
            "sounds": sounds, "tiling_ok": cur >= len(data) - 4,
            "layout": "single" if section == 0 else f"sectioned({len(sections)})",
            "sections": sections, "gaps": gaps, "ids": len(ids),
            "codecs": {c: sum(1 for s in sounds if str(s.get("codec")) == c)
                       for c in sorted({str(s.get("codec", "?")) for s in sounds})}}


def read_bank(data: bytes) -> Dict[str, Any]:
    """Table-based parse when the count field fits (gives ids), else scan."""
    try:
        bank = parse_bank(data)
        bank["layout"] = "single"
        return bank
    except BankError:
        return scan_bank(data)


def ogg_pages(data: bytes) -> List[Dict[str, int]]:
    """Every Ogg page in `data`: offset, size, serial, sequence, granule, eos."""
    out: List[Dict[str, int]] = []
    i = data.find(b"OggS")
    while i != -1 and i + 27 <= len(data):
        nseg = data[i + 26]
        if i + 27 + nseg > len(data):
            break
        size = 27 + nseg + sum(data[i + 27:i + 27 + nseg])
        out.append({"offset": i, "size": size,
                    "granule": struct.unpack_from("<q", data, i + 6)[0],
                    "serial": struct.unpack_from("<I", data, i + 14)[0],
                    "seq": struct.unpack_from("<I", data, i + 18)[0],
                    "eos": 1 if data[i + 5] & 4 else 0})
        i = data.find(b"OggS", i + size)
    return out


def ogg_samples(data: bytes) -> Optional[int]:
    """Total samples a Vorbis stream reaches, from its last page's granule position."""
    pages = ogg_pages(data)
    gp = [p["granule"] for p in pages if p["granule"] >= 0]
    return max(gp) if gp else None


SOURCE_HASH = re.compile(rb"BITSQUID-SOURCE-HASH=([0-9A-Fa-f]{32})")


def source_hash(audio: bytes) -> Optional[str]:
    """The cook pipeline's MD5 of the *source* asset, if the payload carries it.

    Every Vorbis sound has one tag besides the vendor string in its Ogg comment
    header - `BITSQUID-SOURCE-HASH=<32 hex>` - which is why a shipped sound points at
    a name without containing one (FINDINGS 71.8).  PCM payloads have no container
    and no tag.
    """
    m = SOURCE_HASH.search(audio[:8192])
    return m.group(1).decode().lower() if m else None


def index_pages(stream: bytes) -> Dict[int, List[Dict[str, int]]]:
    """`ogg_pages(stream)` grouped by bitserial, seq-ordered - parsed once per bank.

    Without this the stitcher re-parses a whole `.stream` (up to 33 MB, thousands of
    pages) for every truncated sound; with it, a bank's stream is walked once.
    """
    out: Dict[int, List[Dict[str, int]]] = {}
    for p in ogg_pages(stream):
        out.setdefault(p["serial"], []).append(p)
    for v in out.values():
        v.sort(key=lambda p: p["seq"])
    return out


def stitch_vorbis(head: bytes, stream: bytes,
                  stream_pages: Optional[Dict[int, List[Dict[str, int]]]] = None) -> bytes:
    """Complete a truncated Vorbis sound from the bundle's `.stream`.

    A sound longer than 32 KiB ships as a 32,768-byte head in the bank (its last
    Ogg page has EOS clear) plus the rest of its logical stream in `<bundle>.stream`.
    The pages are found by **bits**tream serial + page sequence - the record's 4th
    field is not an offset into the stream (it holds values up to 1e14), but the
    head's last page names the stream and the next sequence number, and the stream
    carries that page.  Measured: every truncated head ends at seq 8 and the
    matching seq 9 page exists, with a higher granule position.
    """
    head_pages = ogg_pages(head)
    if not head_pages:
        return head
    last = head_pages[-1]
    if last["eos"]:
        return head
    want, serial = last["seq"] + 1, last["serial"]
    pages = stream_pages.get(serial, []) if stream_pages is not None else ogg_pages(stream)
    rest = [p for p in pages if p["serial"] == serial and p["seq"] >= want]
    out = head
    for p in rest:
        if p["seq"] != want:
            break
        out += stream[p["offset"]:p["offset"] + p["size"]]
        want += 1
        if p["eos"]:
            break
    return out


def stream_path(bank_name: str, contents: pathlib.Path,
                catalogue: pathlib.Path) -> Optional[pathlib.Path]:
    """`<contents>/<bundle>.stream` for a named bank, via the catalogue."""
    import csv as _csv
    with catalogue.open(newline="", encoding="utf-8", errors="replace") as fh:
        for r in _csv.DictReader(fh):
            if r.get("type") == "timpani_bank" and r.get("name") == bank_name:
                p = contents / f"{r['bundle']}.stream"
                return p if p.exists() else None
    return None


def sound_audio(data: bytes, sound: Dict[str, Any]) -> bytes:
    """The audio bytes of one parsed sound (68-byte header stripped)."""
    return data[sound["offset"] + HEADER_SIZE: sound["offset"] + sound["size"]]


def write_wav(path: pathlib.Path, sound: Dict[str, Any], data: bytes) -> None:
    """Wrap one PCM sound in a WAV header (the bank's payload is headerless)."""
    if sound.get("codec") != "pcm":
        raise BankError(f"write_wav needs a PCM sound, got {sound.get('codec')}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(sound["channels"] or 1)
        w.setsampwidth((sound["bits_per_sample"] or 16) // 8)
        w.setframerate(sound["sample_rate"] or 44100)
        w.writeframes(sound_audio(data, sound))


def extract(bank_path: pathlib.Path, outdir: pathlib.Path,
            limit: Optional[int] = None) -> Dict[str, Any]:
    """Extract every sound: Vorbis -> .ogg (raw slice), PCM -> .wav."""
    data = bank_path.read_bytes()
    bank = read_bank(data)
    written = failed = 0
    stem = bank_path.stem
    for s in bank["sounds"]:
        if limit and written >= limit:
            break
        if "error" in s:
            failed += 1
            continue
        tag = f"{s['index']:04d}" + (f"_{s['id']}" if s.get("id") else "")
        if s["codec"] == "pcm":
            write_wav(outdir / f"{stem}_{tag}.wav", s, data)
        else:
            dst = outdir / f"{stem}_{tag}.ogg"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(sound_audio(data, s))
        written += 1
    return {"bank": str(bank_path), "written": written, "failed": failed,
            "sounds": bank["count"], "codecs": bank["codecs"],
            "tiling_ok": bank["tiling_ok"]}


def selftest(bankdir: pathlib.Path) -> int:
    """Parse every bank under a directory and check the invariants the format implies."""
    banks = sorted(bankdir.rglob("*.timpani_bank"))
    if not banks:
        print(f"no .timpani_bank under {bankdir}")
        return 0
    ok = bad = 0
    sounds = pcm = vorbis = streamed = 0
    for p in banks:
        try:
            bank = read_bank(p.read_bytes())
        except BankError as exc:
            bad += 1
            print(f"  FAIL {p.name:28s} {exc}")
            continue
        good = bank["tiling_ok"]
        ok += good
        bad += not good
        sounds += bank["count"]
        pcm += bank["codecs"].get("pcm", 0)
        vorbis += bank["codecs"].get("vorbis", 0)
        streamed += sum(1 for s in bank["sounds"] if s.get("stream_field"))
        print(f"  {'OK  ' if good else 'FAIL'} {p.name:28s} {bank['count']:5d} sounds  "
              f"{bank['layout']:16s} {bank['codecs']}  "
              f"walk={'to EOF' if bank['tiling_ok'] else 'INCOMPLETE'}")
    print(f"\nbanks: {ok} walked to EOF, {bad} incomplete")
    print(f"sounds: {sounds:,} ({vorbis:,} vorbis, {pcm:,} pcm), "
          f"{streamed:,} with a nonzero stream field")
    return 1 if bad else 0


def _print_info(p: pathlib.Path) -> None:
    bank = read_bank(p.read_bytes())
    print(f"{p.name}: {bank['count']} sounds, {bank['body_size']:,} bytes, "
          f"{bank['layout']} layout, first sound at {bank['table_size']:,}, walk "
          f"{'to EOF' if bank['tiling_ok'] else 'INCOMPLETE'}")
    for s in bank["sounds"][:12]:
        print(f"  [{s['index']:3d}] {s['id']}  off {s['offset']:>10,}  size {s['size']:>9,}  "
              f"{str(s.get('codec', '?')):7s} {s.get('channels', '?')}ch "
              f"{s.get('sample_rate', '?')}Hz {s.get('frames', 0):>9,} frames  "
              f"{s.get('duration') or 0:.3f}s"
              + (f"  stream+{s['stream_field']:,}" if s["stream_field"] else ""))
    if bank["count"] > 12:
        print(f"  ... {bank['count'] - 12} more")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("info", "list"):
        s = sub.add_parser(name)
        s.add_argument("bank")
        if name == "list":
            s.add_argument("--json", action="store_true")
    e = sub.add_parser("extract")
    e.add_argument("bank")
    e.add_argument("outdir")
    e.add_argument("--limit", type=int)
    src = sub.add_parser("sources", help="write the BITSQUID-SOURCE-HASH manifest")
    src.add_argument("export", nargs="?", default="")
    src.add_argument("--out", default="")
    t = sub.add_parser("selftest")
    t.add_argument("--banks", default="")
    args = ap.parse_args(argv)

    if args.cmd == "sources":
        import csv as _csv
        exp = pathlib.Path(args.export).expanduser() if args.export else             pathlib.Path.home() / "Documents" / "Coding" / "Gauntlet-Export"
        dst = pathlib.Path(args.out).expanduser() if args.out else             exp / "view" / "mp3" / "timpani" / "_source_hashes.tsv"
        banks = sorted((exp / "named").rglob("*.timpani_bank")) +                 sorted((exp / "unresolved").rglob("*.timpani_bank"))
        n = tagged = 0
        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open("w", newline="") as fh:
            w = _csv.writer(fh, delimiter="\t")
            w.writerow(["bank", "sound_index", "sound_id", "section", "source_md5"])
            for b in banks:
                data = b.read_bytes()
                for snd in read_bank(data)["sounds"]:
                    audio = sound_audio(data, snd)
                    sh = source_hash(audio)
                    n += 1
                    tagged += bool(sh)
                    w.writerow([b.stem, snd["index"], snd.get("id") or "",
                                snd.get("section", 0), sh or ""])
        print(f"{n:,} sounds, {tagged:,} with a source hash -> {dst}")
        return 0
    if args.cmd == "selftest":
        default = pathlib.Path.home() / "Documents" / "Coding" / "Gauntlet-Export" / "named"
        return selftest(pathlib.Path(args.banks).expanduser() if args.banks else default)
    bank = pathlib.Path(args.bank).expanduser()
    if args.cmd == "info":
        _print_info(bank)
        return 0
    if args.cmd == "list":
        bank_data = parse_bank(bank.read_bytes())
        print(json.dumps(bank_data, indent=2) if args.json
              else "\n".join(f"{s['id']}\t{s.get('codec', '?')}\t{s['offset']}\t{s['size']}"
                             for s in bank_data["sounds"]))
        return 0
    res = extract(bank, pathlib.Path(args.outdir).expanduser(), args.limit)
    print(f"{res['bank']}: {res['written']} written, {res['failed']} failed, "
          f"of {res['sounds']} sounds {res['codecs']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
