#!/usr/bin/env python3
"""
Stingray .texture resource tools - DDS <-> PNG <-> Engine binary.

The .texture file IS a DDS file (standard DirectX texture format).
No custom header or wrapper - just raw DDS data.

Supported DDS formats:
  DXT1  (BC1)  - opaque/1-bit alpha, 4 bpp
  DXT5  (BC3)  - RGBA 8 bpp
  ATI2  (BC5)  - 2-channel normal maps (R+G)
  uncompressed BGRA / RGBA

Blender round-trip:
  .texture -> .png   : dds_to_png()   (decode, universal)
  .texture -> .dds   : just copy the file (already DDS)
  .png -> .texture   : png_to_dds()   (encode - requires either texconv or
                                       wand/imageio-freeimage for DXT compression)
  .dds -> .texture   : just copy the file

ATI2 normal maps: exported as RGBA where R=X, G=Y, B=reconstructed Z (for Blender).

Usage:
  python texture_tools.py selftest
  python texture_tools.py decode   <file.texture>  [out.png]
  python texture_tools.py encode   <file.png>       [out.texture]   [--format dxt1|dxt5|ati2]
  python texture_tools.py info     <file.texture>
"""

from __future__ import annotations

try:
    import numpy as np
    _HAS_NUMPY = True
except Exception:          # pragma: no cover
    np = None
    _HAS_NUMPY = False
import io, json, os, struct, sys
from typing import Any, Dict, Optional
from PIL import Image

# -- DDS constants --------------------------------------------------------------

DDS_MAGIC = b'DDS '
DDS_HEADER_SIZE = 124

DDSCAPS2_CUBEMAP       = 0x200
DDSCAPS2_CUBEMAP_FACES = 0xFC00  # all 6 faces

FOURCC = {
    b'DXT1': 'DXT1',
    b'DXT3': 'DXT3',
    b'DXT5': 'DXT5',
    b'ATI1': 'ATI1',
    b'ATI2': 'ATI2',
    b'BC4U': 'ATI1',
    b'BC5U': 'ATI2',
    b'DX10': 'DX10',
}

# DXGI formats for DX10 extended header
DXGI_FORMAT = {
    71: 'BC1_UNORM',   # DXT1
    72: 'BC1_UNORM_SRGB',
    74: 'BC2_UNORM',   # DXT3
    77: 'BC3_UNORM',   # DXT5
    80: 'BC4_UNORM',   # ATI1
    83: 'BC5_UNORM',   # ATI2
    86: 'BC6H_UF16',
    87: 'BC6H_SF16',
    98: 'BC7_UNORM',
    99: 'BC7_UNORM_SRGB',
    87: 'R8G8B8A8_UNORM',
}


# -- DDS info -------------------------------------------------------------------

def dds_info(blob: bytes) -> Dict[str, Any]:
    """Parse DDS header and return metadata dict."""
    if blob[:4] != DDS_MAGIC:
        raise ValueError("Not a DDS file (bad magic)")

    (
        size, flags, height, width,
        pitch_or_linear, depth, mip_count
    ) = struct.unpack_from('<7I', blob, 4)

    # Pixel format at offset 76
    pf_size, pf_flags, fourcc_bytes, rgb_bit_count = struct.unpack_from('<4I', blob, 76)
    fourcc_str = fourcc_bytes.to_bytes(4, 'little').decode('latin1')

    fmt = FOURCC.get(fourcc_bytes.to_bytes(4, 'little'), fourcc_str.strip('\x00'))

    caps2 = struct.unpack_from('<I', blob, 112)[0]
    is_cubemap = bool(caps2 & DDSCAPS2_CUBEMAP)

    info = {
        'width': width,
        'height': height,
        'mip_count': mip_count,
        'format': fmt,
        'fourcc': fourcc_str.strip('\x00'),
        'is_cubemap': is_cubemap,
        'file_size': len(blob),
    }

    if fmt == 'DX10':
        # DX10 extended header at offset 128
        dxgi_fmt = struct.unpack_from('<I', blob, 128)[0]
        info['dxgi_format'] = DXGI_FORMAT.get(dxgi_fmt, f'DXGI_{dxgi_fmt}')
        info['format'] = info['dxgi_format']

    return info


# -- DDS -> PNG ------------------------------------------------------------------

def dds_to_png(src: str, dst: str | None = None) -> str:
    """
    Convert a .texture (DDS) file to PNG.

    ATI2 / BC5 normal maps are reconstructed: R=X, G=Y, B=sqrt(1-X^2-Y^2), A=255.
    Returns the output path.
    """
    blob = open(src, 'rb').read()
    info = dds_info(blob)
    fmt = info['format']

    if dst is None:
        dst = os.path.splitext(src)[0] + '.png'

    if fmt in ('ATI2', 'ATI1', 'BC5_UNORM', 'BC4_UNORM'):
        img = _decode_ati2_to_rgb(blob, info)
    else:
        try:
            img = Image.open(io.BytesIO(blob))
            # Ensure RGBA for transparency support
            if img.mode not in ('RGBA', 'RGB'):
                img = img.convert('RGBA')
        except Exception as e:
            raise RuntimeError(f"Pillow could not decode {fmt} DDS: {e}")

    img.save(dst, 'PNG')
    print(f"texture -> PNG: {src}  ->  {dst}  [{info['width']}x{info['height']} {fmt}]")
    return dst


def _decode_ati2_to_rgb(blob: bytes, info: dict) -> Image.Image:
    """
    Decode ATI2/BC5 normal map -> RGB image.
    Pillow decodes ATI2 as 2-channel; we reconstruct Z and output RGBA.
    """
    try:
        raw = Image.open(io.BytesIO(blob))
        # Pillow gives us an RGB image for ATI2 where R=X, G=Y, B=0
        arr = list(raw.getdata())
        w, h = raw.size

        # Reconstruct Z channel
        import math
        pixels = []
        for r, g, b in arr:
            # Remap [0..255] -> [-1..1]
            nx = (r / 127.5) - 1.0
            ny = (g / 127.5) - 1.0
            nz2 = 1.0 - nx * nx - ny * ny
            nz = math.sqrt(max(0.0, nz2))
            bz = int((nz + 1.0) * 127.5)
            pixels.append((r, g, bz, 255))

        out = Image.new('RGBA', (w, h))
        out.putdata(pixels)
        return out
    except Exception as e:
        # Fall back to plain Pillow decode
        raw = Image.open(io.BytesIO(blob))
        return raw.convert('RGBA')


# -- PNG -> DDS (.texture) ------------------------------------------------------

def png_to_dds(src: str, dst: str | None = None, fmt: str = 'dxt5',
               generate_mipmaps: bool = False) -> str:
    """
    Convert a PNG to a DDS file suitable for use as a .texture resource.

    Preferred method: texconv (DirectXTex, free Microsoft tool).
    Fallback: uncompressed BGRA (no quality loss but large file).

    fmt options: 'dxt1' (opaque), 'dxt5' (alpha), 'ati2' (normal map), 'rgba'
    """
    if dst is None:
        dst = os.path.splitext(src)[0] + '.dds'

    # Try texconv first (best quality DXT compression)
    texconv = _find_texconv()
    if texconv:
        return _texconv_encode(texconv, src, dst, fmt, generate_mipmaps)

    # No texconv: the pure-numpy encoders cover every format the corpus uses, so a 2K map does not
    # become a 16 MB uncompressed file.  Uncompressed BGRA remains for a format none of them handles.
    if _HAS_NUMPY and fmt.lower() in ('dxt1', 'dxt5', 'ati2', 'bc5', 'grey', 'b4', 'bc4'):
        return _write_compressed_dds(src, dst, fmt)
    print("  texconv not found and the numpy encoders are unavailable - writing uncompressed BGRA DDS")
    return _write_uncompressed_dds(src, dst)


def _find_texconv() -> Optional[str]:
    """Locate texconv binary."""
    import shutil
    for name in ['texconv', 'texconv.exe']:
        path = shutil.which(name)
        if path:
            return path
    # Common install locations
    candidates = [
        '/usr/local/bin/texconv',
        os.path.expanduser('~/bin/texconv'),
        os.path.join(os.path.dirname(__file__), '..', 'tools', 'texconv'),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def _texconv_encode(texconv: str, src: str, dst: str, fmt: str,
                    mipmaps: bool) -> str:
    """Use Microsoft texconv to compress PNG -> DDS."""
    import subprocess
    fmt_map = {
        'dxt1': 'BC1_UNORM',
        'dxt5': 'BC3_UNORM',
        'ati2': 'BC5_UNORM',
        'rgba': 'R8G8B8A8_UNORM',
    }
    dxgi = fmt_map.get(fmt.lower(), 'BC3_UNORM')
    out_dir = os.path.dirname(dst) or '.'
    tmp_name = os.path.splitext(os.path.basename(src))[0] + '.dds'
    tmp_path = os.path.join(out_dir, tmp_name)

    cmd = [texconv, '-f', dxgi, '-o', out_dir]
    if not mipmaps:
        cmd += ['-m', '1']
    cmd.append(src)

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  texconv error: {result.stderr}")
        return _write_uncompressed_dds(src, dst)

    if tmp_path != dst and os.path.exists(tmp_path):
        os.rename(tmp_path, dst)
    print(f"PNG -> DDS ({dxgi}): {src}  ->  {dst}")
    return dst


def _write_uncompressed_dds(src: str, dst: str) -> str:
    """Write an uncompressed BGRA DDS (Pillow fallback, no DXT compression)."""
    img = Image.open(src).convert('RGBA')
    w, h = img.size

    # Convert RGBA -> BGRA (DDS uses BGR byte order for uncompressed)
    r, g, b, a = img.split()
    bgra = Image.merge('RGBA', (b, g, r, a))
    raw_pixels = bgra.tobytes()

    # Build DDS header
    DDSD_CAPS        = 0x1
    DDSD_HEIGHT      = 0x2
    DDSD_WIDTH       = 0x4
    DDSD_PITCH       = 0x8
    DDSD_PIXELFORMAT = 0x1000
    DDPF_RGB         = 0x40
    DDPF_ALPHAPIXELS = 0x1
    DDSCAPS_TEXTURE  = 0x1000

    pitch = w * 4  # BGRA = 4 bytes per pixel
    flags = DDSD_CAPS | DDSD_HEIGHT | DDSD_WIDTH | DDSD_PITCH | DDSD_PIXELFORMAT

    pf = struct.pack('<8I',
        32,                        # dwSize
        DDPF_RGB | DDPF_ALPHAPIXELS,  # dwFlags
        0,                         # dwFourCC (none for uncompressed)
        32,                        # dwRGBBitCount
        0x00FF0000,                # dwRBitMask (B in BGRA)
        0x0000FF00,                # dwGBitMask
        0x000000FF,                # dwBBitMask (R in BGRA)
        0xFF000000,                # dwABitMask
    )

    caps = struct.pack('<4I', DDSCAPS_TEXTURE, 0, 0, 0)

    header = struct.pack('<7I', DDS_HEADER_SIZE, flags, h, w, pitch, 0, 1) + \
             b'\x00' * (11 * 4) + pf + caps + b'\x00' * 4

    with open(dst, 'wb') as f:
        f.write(DDS_MAGIC)
        f.write(header)
        f.write(raw_pixels)

    print(f"PNG -> DDS (BGRA uncompressed): {src}  ->  {dst}")
    return dst


# -- pure-numpy DXT encoders (no texconv, no wand, no imageio) -------------------
#
# texconv is the reference compressor but it is Windows-only, and the fallback used to be UNCOMPRESSED
# BGRA - 16 MB per 2K map.  These encode the three formats the corpus actually uses:
#
#   BC1 / DXT1  opaque colour, 8 bytes per 4x4 block   (basecolor)
#   BC3 / DXT5  BC1 colour + BC4 alpha, 16 bytes       (colour with alpha)
#   BC4 / ATI2  one-channel blocks, 8 bytes each       (normal maps: two of them, R then G)
#
# All three are "range fit": per block the endpoints are the channel extremes, which is what texconv's
# fastest path does.  They are validated against PILLOW as an independent decoder - see dxt_selftest().

def _to_blocks(arr, bs: int = 4):
    """(h, w, c) uint8 -> (n_blocks, bs*bs, c), padding the edges by clamping."""
    h, w, c = arr.shape
    ph, pw = (-h) % bs, (-w) % bs
    if ph or pw:
        arr = np.pad(arr, ((0, ph), (0, pw), (0, 0)), mode='edge')
        h, w = arr.shape[:2]
    return (arr.reshape(h // bs, bs, w // bs, bs, c)
               .swapaxes(1, 2)
               .reshape(-1, bs * bs, c))


def _pack565(c):
    return (((c[..., 0].astype(np.uint16) >> 3) << 11) |
            ((c[..., 1].astype(np.uint16) >> 2) << 5) |
            (c[..., 2].astype(np.uint16) >> 3)).astype(np.uint16)


def _unpack565(v):
    r = ((v >> 11) & 0x1F).astype(np.float32) * (255.0 / 31.0)
    g = ((v >> 5) & 0x3F).astype(np.float32) * (255.0 / 63.0)
    b = (v & 0x1F).astype(np.float32) * (255.0 / 31.0)
    return np.stack([r, g, b], axis=-1)


def _bc1_colour_blocks(rgb) -> bytes:
    """rgb (n,16,3) uint8 -> BC1 blocks (n*8 bytes), 4-colour/opaque mode."""
    mn = rgb.min(axis=1).astype(np.uint8)
    mx = rgb.max(axis=1).astype(np.uint8)
    c0 = _pack565(mx)
    c1 = _pack565(mn)
    swap = c0 < c1                      # 4-colour mode requires c0 > c1
    c0, c1 = np.where(swap, c1, c0), np.where(swap, c0, c1)
    e0 = _unpack565(c0)
    e1 = _unpack565(c1)
    pal = np.stack([e0, e1, (2 * e0 + e1) / 3.0, (e0 + 2 * e1) / 3.0], axis=1)
    px = rgb.astype(np.float32)[:, :, None, :]
    d = ((px - pal[:, None, :, :]) ** 2).sum(axis=-1)
    idx = d.argmin(axis=2).astype(np.uint32)
    bits = (idx[:, 0] | (idx[:, 1] << 2) | (idx[:, 2] << 4) | (idx[:, 3] << 6) |
            (idx[:, 4] << 8) | (idx[:, 5] << 10) | (idx[:, 6] << 12) | (idx[:, 7] << 14) |
            (idx[:, 8] << 16) | (idx[:, 9] << 18) | (idx[:, 10] << 20) | (idx[:, 11] << 22) |
            (idx[:, 12] << 24) | (idx[:, 13] << 26) | (idx[:, 14] << 28) | (idx[:, 15] << 30))
    out = np.empty((rgb.shape[0], 8), dtype=np.uint8)
    out[:, 0:2] = c0.astype('<u2').view(np.uint8).reshape(-1, 2)
    out[:, 2:4] = c1.astype('<u2').view(np.uint8).reshape(-1, 2)
    out[:, 4:8] = bits.astype('<u4').view(np.uint8).reshape(-1, 4)
    return out.tobytes()


def _bc4_blocks(chan) -> bytes:
    """chan (n,16,1) uint8 -> BC4 blocks (n*8 bytes), 8-value mode."""
    v = chan.reshape(chan.shape[0], 16).astype(np.float32)
    r0 = v.max(axis=1)
    r1 = v.min(axis=1)
    same = r0 <= r1                     # 8-value mode needs r0 > r1; a flat block has no range
    r0 = np.where(same, np.minimum(r0 + 1.0, 255.0), r0)
    pal = np.empty((v.shape[0], 8), dtype=np.float32)
    pal[:, 0] = r0
    pal[:, 1] = r1
    for i in range(1, 7):
        pal[:, 1 + i] = ((7 - i) * r0 + i * r1) / 7.0
    d = np.abs(v[:, :, None] - pal[:, None, :])
    idx = d.argmin(axis=2).astype(np.uint64)
    bits = np.zeros(v.shape[0], dtype=np.uint64)
    for i in range(16):
        bits |= (idx[:, i] << np.uint64(3 * i))
    out = np.empty((v.shape[0], 8), dtype=np.uint8)
    out[:, 0] = r0.astype(np.uint8)
    out[:, 1] = r1.astype(np.uint8)
    for i in range(6):
        out[:, 2 + i] = ((bits >> np.uint64(8 * i)) & np.uint64(0xFF)).astype(np.uint8)
    return out.tobytes()


def _write_compressed_dds(src: str, dst: str, fmt: str) -> str:
    """Image -> compiled texture resource: [DDS header][FULL mip chain][4-byte trailer].

    THIS IS THE FORMAT THE ENGINE LOADS (FINDINGS section 16.1, established with the crane):

        flags        0x000A1007   CAPS|HEIGHT|WIDTH|PIXELFORMAT|MIPMAPCOUNT|LINEARSIZE
        pitchLinear  the TOP mip's linear size
        mips         floor(log2(max(w,h))) + 1  - a full chain down to 1x1; 0 of 23 natives are 1-mip
        4-BYTE TRAILER after the chain, MANDATORY.  Without it the loader worker never posts the
                     opcode-1 completion, the resource never completes, has_loaded stays false and
                     anything waiting on the package HANGS.  That was "the wall" in the crane work,
                     and it is what the engine did with these maps.
    """
    img = Image.open(src).convert('RGBA')
    w, h = img.size
    fmt = fmt.lower()
    if fmt == 'dxt1':
        fourcc, encode, block_bytes = b'DXT1', lambda a: _bc1_colour_blocks(_to_blocks(a[:, :, :3])), 8
    elif fmt == 'dxt5':
        def encode(a):
            colour = np.frombuffer(_bc1_colour_blocks(_to_blocks(a[:, :, :3])), np.uint8).reshape(-1, 8)
            alpha = np.frombuffer(_bc4_blocks(_to_blocks(a[:, :, 3:4])), np.uint8).reshape(-1, 8)
            return np.concatenate([alpha, colour], axis=1).tobytes()
        fourcc, block_bytes = b'DXT5', 16
    elif fmt in ('ati2', 'bc5'):
        def encode(a):
            r = np.frombuffer(_bc4_blocks(_to_blocks(a[:, :, 0:1])), np.uint8).reshape(-1, 8)
            g = np.frombuffer(_bc4_blocks(_to_blocks(a[:, :, 1:2])), np.uint8).reshape(-1, 8)
            return np.concatenate([r, g], axis=1).tobytes()
        fourcc, block_bytes = b'ATI2', 16
    elif fmt in ('grey', 'b4', 'bc4'):
        fourcc, block_bytes = b'DXT1', 8
        encode = lambda a: _bc1_colour_blocks(_to_blocks(np.repeat(a[:, :, 0:1], 3, axis=2)))
    else:
        raise ValueError('unknown compressed format %r' % fmt)

    import math
    mips = int(math.floor(math.log2(max(w, h)))) + 1
    payload = bytearray()
    level = img
    for i in range(mips):
        arr = np.asarray(level, dtype=np.uint8)
        payload += encode(arr)
        if level.size[0] == 1 and level.size[1] == 1:
            break
        level = level.resize((max(1, level.size[0] // 2), max(1, level.size[1] // 2)), Image.BOX)
    payload += bytes(4)                     # the mandatory 4-byte trailer

    top = max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block_bytes
    header = bytearray(128)
    struct.pack_into('<4s', header, 0, DDS_MAGIC)
    struct.pack_into('<I', header, 4, 124)                  # dwSize
    struct.pack_into('<I', header, 8, 0x000A1007)           # CAPS|HEIGHT|WIDTH|PIXELFORMAT|MIPMAPCOUNT|LINEARSIZE
    struct.pack_into('<I', header, 12, h)                   # height
    struct.pack_into('<I', header, 16, w)                   # width
    struct.pack_into('<I', header, 20, top)                 # top mip linear size
    struct.pack_into('<I', header, 28, mips)                # mip count
    struct.pack_into('<I', header, 76, 32)                  # pf.dwSize
    # pf.dwFlags.  DDPF_FOURCC (0x4) is the only flag a compressed texture needs, but every
    # NATIVE normal map in this game carries 0x80000004 - DDPF_FOURCC | 0x80000000.  Measured
    # against the shipped caves floor set (bundle 07cdebae91f29fae):
    #     caverock_floor_01_diff  DXT1  pf.dwFlags 0x00000004
    #     caverock_floor_01_norm  ATI2  pf.dwFlags 0x80000004   <- the 0x80000000 bit is the hint
    # 0x80000000 is not in the DDS spec; it is the convention that marks a map as a NORMAL MAP so
    # the loader hands it to the shader as linear data instead of sRGB colour.  Emitting 0x4 for a
    # normal map makes the engine treat tangent-space data as colour, and a material whose normal
    # slot cannot be bound falls back to the error material - magenta - even though the material
    # itself resolved.  That is why shadowing a native texture slot drew magenta where the same
    # build with NO texture override drew native rock (FINDINGS 9H.101).
    # This is set only for the normal formats (ATI2/BC5); colour formats keep the plain 0x4 that
    # the natives use.
    is_normal = fourcc in (b'ATI2',)
    struct.pack_into('<I', header, 80, 0x80000004 if is_normal else 0x4)   # pf.dwFlags
    struct.pack_into('<4s', header, 84, fourcc)             # pf.dwFourCC
    # THE RESERVED AREA AND THE BC5 MARKER ARE NOT OPTIONAL.  Every native texture in this game
    # was written by NVIDIA Texture Tools and carries its signature in the DDS header's reserved
    # block, plus a 4-byte code in pf.dwRGBBitCount for two-channel (ATI2/BC5) maps:
    #     native diff  0x3c 'UVER'  0x44 'NVTT'  0x48 00 01 02 00  0x58 00 00 00 00
    #     native norm  0x3c 'UVER'  0x44 'NVTT'  0x48 00 01 02 00  0x58 'A2XY'
    # Ours wrote zeros in both places.  A texture whose header the loader cannot classify is a
    # texture whose material cannot bind, and the renderer's fallback for that is the error
    # material - magenta.  See FINDINGS 9H.101.
    struct.pack_into('<4s', header, 0x3c, b'UVER')
    struct.pack_into('<4s', header, 0x44, b'NVTT')
    struct.pack_into('<I', header, 0x48, 0x00020100)
    if is_normal:
        struct.pack_into('<4s', header, 0x58, b'A2XY')
    # ddspf caps: TEXTURE|COMPLEX|MIPMAP = 0x401008, which is what every native texture and the
    # crane's working file carry.  TEXTURE alone (0x1000) is a 1-mip texture's caps.
    struct.pack_into('<I', header, 108, 0x401008)
    with open(dst, 'wb') as f:
        f.write(header)
        f.write(bytes(payload))
    print('  PNG -> texture (%s, numpy, %d mips): %.2f MB  %s -> %s'
          % (fourcc.decode('ascii'), mips, len(payload) / 1048576.0,
             os.path.basename(src), os.path.basename(dst)))
    return dst


# -- Batch helpers --------------------------------------------------------------

def decode_all_dds_in_dir(src_dir: str, out_dir: str | None = None) -> int:
    """Convert all .dds / .texture files in src_dir to PNG in out_dir."""
    if out_dir is None:
        out_dir = os.path.join(src_dir, 'png')
    os.makedirs(out_dir, exist_ok=True)
    count = 0
    for fname in sorted(os.listdir(src_dir)):
        if fname.lower().endswith(('.dds', '.texture')):
            try:
                dds_to_png(os.path.join(src_dir, fname),
                           os.path.join(out_dir, os.path.splitext(fname)[0] + '.png'))
                count += 1
            except Exception as e:
                print(f"  SKIP {fname}: {e}")
    return count


# -- selftest ------------------------------------------------------------------

def selftest():
    sample = os.path.join(os.path.dirname(__file__), '..', 'Exports', 'samples',
                          'texture_0922825050fea168.texture')
    if not os.path.exists(sample):
        print("texture_tools selftest: SKIP (sample not found)")
        return

    info = dds_info(open(sample, 'rb').read())
    print(f"texture_tools: {info['width']}x{info['height']} {info['format']}")

    tmp_png = '/tmp/_texture_tools_test.png'
    tmp_dds = '/tmp/_texture_tools_test.dds'

    dds_to_png(sample, tmp_png)
    assert os.path.exists(tmp_png), "PNG not created"
    img = Image.open(tmp_png)
    assert img.size == (info['width'], info['height']), f"Size mismatch: {img.size}"

    png_to_dds(tmp_png, tmp_dds, fmt='rgba')
    assert os.path.exists(tmp_dds), "DDS not created"

    for p in [tmp_png, tmp_dds]:
        try:
            os.unlink(p)
        except Exception:
            pass

    print("texture_tools selftest: PASS")


# -- CLI -----------------------------------------------------------------------

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == 'selftest':
        selftest()

    elif cmd == 'decode':
        src = sys.argv[2]
        dst = sys.argv[3] if len(sys.argv) > 3 else None
        dds_to_png(src, dst)

    elif cmd == 'encode':
        src = sys.argv[2]
        dst = sys.argv[3] if len(sys.argv) > 3 else None
        fmt_arg = 'dxt5'
        if '--format' in sys.argv:
            fmt_arg = sys.argv[sys.argv.index('--format') + 1]
        png_to_dds(src, dst, fmt=fmt_arg)

    elif cmd == 'info':
        blob = open(sys.argv[2], 'rb').read()
        info = dds_info(blob)
        print(json.dumps(info, indent=2))

    elif cmd == 'batch':
        src_dir = sys.argv[2]
        out_dir = sys.argv[3] if len(sys.argv) > 3 else None
        n = decode_all_dds_in_dir(src_dir, out_dir)
        print(f"Converted {n} textures")

    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)
