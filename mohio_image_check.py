# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""IS THIS IMAGE WHOLE? A structural check of an uploaded raster image (MIO-IMG-001 Phase 2, 2026-12-08).

Phase 1 reads the format from the first bytes, so a text file named logo.png is refused. It does not read
past them, so a file that is a JPEG's three signature bytes and then anything at all was accepted, stored
and served back as the photograph it claims to be. This reads the rest: every format's own structure, from
its first byte to its end, with nothing decoded and no dependency beyond the standard library (RULED by Ron
2026-12-08: the hand-written checker, not a decoder).

What it proves, per format:
  PNG   IHDR first with legal values, every chunk inside the file with a correct CRC, the IDAT run unbroken,
        IEND last; the image data inflates to EXACTLY the size its dimensions call for (each row starting
        with a legal filter byte), and inflating stops the moment it would pass that size, so a small file
        that inflates to gigabytes is refused after reading at most what a real image of that size needs.
  JPEG  every marker segment inside the file, a frame header (SOF) with its dimensions and components,
        a scan (SOS) after it with entropy data, and the end-of-image marker. Bytes after the end-of-image
        marker are allowed: cameras append their own data there.
  GIF   the screen descriptor and colour tables, every block and data sub-block to the trailer, at least
        one image, each with a legal LZW code size.
  WebP  the RIFF size, every chunk inside it, and a VP8, VP8L or VP8X header with its dimensions; an
        extended file must carry image data.
  BMP   the file and pixel-data offsets inside the file, a known header, one plane, a known bit depth, and
        for uncompressed pixels, enough bytes for every row.
  TIFF  the first image directory inside the file, its width and length, and every strip or tile it names
        lying inside the file.
What it does not prove: that the compressed pixel data of a JPEG, GIF or WebP decodes to the picture. That
needs a decoder; the file is at least the format it claims, whole, of a size its dimensions allow, and is
served under nosniff with the type its bytes are.

The limits are environment-configured (no hardwired policy): MOHIO_IMAGE_MAX_WIDTH, MOHIO_IMAGE_MAX_HEIGHT
and MOHIO_IMAGE_MAX_PIXELS. A value that is not a positive whole number refuses loudly.
"""
import os
import struct
import zlib

DEFAULT_MAX_WIDTH = 20000
DEFAULT_MAX_HEIGHT = 20000
DEFAULT_MAX_PIXELS = 100_000_000   # a 108-megapixel phone photo passes; set MOHIO_IMAGE_MAX_PIXELS to tighten


class ImageLimitSettingError(ValueError):
    """A limit setting that is not a positive whole number. Raised, never defaulted around."""


def limits():
    """(max width, max height, max pixels) from the environment, each defaulting when unset."""
    out = []
    for name, default in (("MOHIO_IMAGE_MAX_WIDTH", DEFAULT_MAX_WIDTH),
                          ("MOHIO_IMAGE_MAX_HEIGHT", DEFAULT_MAX_HEIGHT),
                          ("MOHIO_IMAGE_MAX_PIXELS", DEFAULT_MAX_PIXELS)):
        raw = os.environ.get(name)
        if raw is None or raw.strip() == "":
            out.append(default)
            continue
        text = raw.strip().replace("_", "")
        val = int(text) if text.isdigit() else 0
        if val <= 0:
            raise ImageLimitSettingError(
                f"{name} is set to {raw!r}, which is not a positive whole number, so no image size limit can "
                f"be applied. Set it to a number of pixels, for example {name}={default}, or unset it to use "
                f"{default}.")
        out.append(val)
    return tuple(out)


class _Bad(Exception):
    pass


def _need(cond, why):
    if not cond:
        raise _Bad(why)


def problem(raw, fmt, max_width=None, max_height=None, max_pixels=None):
    """None when `raw` is a whole image of format `fmt` within the limits; otherwise what is wrong, in words
    a person can act on. `fmt` is what the signature said (png, jpeg, gif, webp, bmp, tiff)."""
    if max_width is None or max_height is None or max_pixels is None:
        _w, _h, _p = limits()
        max_width = _w if max_width is None else max_width
        max_height = _h if max_height is None else max_height
        max_pixels = _p if max_pixels is None else max_pixels
    raw = bytes(raw)
    try:
        size = {"png": _png, "jpeg": _jpeg, "gif": _gif, "webp": _webp, "bmp": _bmp, "tiff": _tiff}[fmt](
            raw, (max_width, max_height, max_pixels))
    except _Bad as e:
        return str(e)
    except KeyError:
        return f"its format ({fmt}) is not one this check knows"
    except (struct.error, IndexError, ValueError, zlib.error):
        return "it ends or breaks inside its own structure"
    w, h = size
    return _too_big(w, h, (max_width, max_height, max_pixels))


def _too_big(w, h, lim):
    mw, mh, mp = lim
    if w <= 0 or h <= 0:
        return f"it says it is {w} by {h} pixels, which is no image"
    if w > mw or h > mh:
        return (f"it is {w} by {h} pixels, larger than the {mw} by {mh} allowed "
                f"(MOHIO_IMAGE_MAX_WIDTH, MOHIO_IMAGE_MAX_HEIGHT)")
    if w * h > mp:
        return (f"it is {w} by {h} pixels, {w * h:,} in all, more than the {mp:,} allowed "
                f"(MOHIO_IMAGE_MAX_PIXELS)")
    return None


# ── PNG ──────────────────────────────────────────────────────────────────────────────────────────────
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def _png(raw, lim):
    pos, chunks = 8, []
    while pos < len(raw):
        _need(pos + 12 <= len(raw), "a chunk runs past the end of the file")
        n = struct.unpack(">I", raw[pos:pos + 4])[0]
        ctype = raw[pos + 4:pos + 8]
        _need(pos + 12 + n <= len(raw), "a chunk runs past the end of the file")
        _need(all(65 <= b <= 90 or 97 <= b <= 122 for b in ctype), "a chunk has no valid name")
        body = raw[pos + 8:pos + 8 + n]
        crc = struct.unpack(">I", raw[pos + 8 + n:pos + 12 + n])[0]
        _need(zlib.crc32(ctype + body) & 0xFFFFFFFF == crc,
              f"its {ctype.decode('latin-1')} chunk fails its checksum")
        chunks.append((ctype, body))
        pos += 12 + n
        if ctype == b"IEND":
            break
    _need(chunks and chunks[0][0] == b"IHDR" and len(chunks[0][1]) == 13, "it has no header chunk (IHDR) first")
    _need(chunks[-1][0] == b"IEND", "it has no end chunk (IEND)")
    w, h, depth, ctype, comp, filt, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    _need(ctype in _PNG_CHANNELS and depth in _PNG_DEPTHS[ctype], "its header names an impossible colour type and depth")
    _need(comp == 0 and filt == 0 and interlace in (0, 1), "its header names an unknown compression, filter or interlace")
    big = _too_big(w, h, lim)
    if big:
        raise _Bad(big)
    names = [c[0] for c in chunks]
    _need(b"IDAT" in names, "it has no image data (IDAT)")
    first, last = names.index(b"IDAT"), len(names) - 1 - names[::-1].index(b"IDAT")
    _need(all(n == b"IDAT" for n in names[first:last + 1]), "its image data (IDAT) is split by other chunks")
    _need(ctype != 3 or b"PLTE" in names[:first], "it is a palette image with no palette (PLTE) before its data")
    bpp = _PNG_CHANNELS[ctype] * depth
    rows = []                                    # (row count, bytes per row incl. the filter byte)
    if interlace == 0:
        rows.append((h, 1 + (w * bpp + 7) // 8))
    else:
        for x0, y0, dx, dy in _ADAM7:
            pw, ph = (w - x0 + dx - 1) // dx if w > x0 else 0, (h - y0 + dy - 1) // dy if h > y0 else 0
            if pw and ph:
                rows.append((ph, 1 + (pw * bpp + 7) // 8))
    expected = sum(n * r for n, r in rows)
    # INFLATED WITH A CEILING: never more than the image's own size plus one byte is produced, so a
    # compression bomb costs what a real image of its stated size costs and no more.
    d = zlib.decompressobj()
    out = bytearray()
    for ctype_, body in chunks[first:last + 1]:
        out += d.decompress(body, expected + 1 - len(out))
        _need(len(out) <= expected, "its image data inflates to more than its dimensions allow")
        _need(not d.unconsumed_tail, "its image data inflates to more than its dimensions allow")
    out += d.flush(expected + 1 - len(out)) if len(out) <= expected else b""
    _need(d.eof, "its image data is cut off before its end")
    _need(len(out) == expected, "its image data is not the size its dimensions call for")
    i = 0
    for n, r in rows:
        for _ in range(n):
            _need(out[i] <= 4, "a row of its image data starts with an unknown filter")
            i += r
    return w, h


# ── JPEG ─────────────────────────────────────────────────────────────────────────────────────────────
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _jpeg(raw, lim):
    _need(raw[:2] == b"\xff\xd8", "it does not start with a JPEG start-of-image marker")
    pos, size, scans, n = 2, None, 0, len(raw)
    while True:
        _need(pos < n, "it ends before its end-of-image marker")
        _need(raw[pos] == 0xFF, "a segment does not start with a marker")
        while pos < n and raw[pos] == 0xFF:      # fill bytes before a marker are legal
            pos += 1
        _need(pos < n, "it ends before its end-of-image marker")
        m = raw[pos]
        pos += 1
        if m == 0xD9:
            break                                 # end of image; anything after it is a trailer
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            continue
        _need(m != 0x00 and m != 0xD8, "a marker appears where none is allowed")
        _need(pos + 2 <= n, "a segment runs past the end of the file")
        seg = struct.unpack(">H", raw[pos:pos + 2])[0]
        _need(seg >= 2 and pos + seg <= n, "a segment runs past the end of the file")
        body = raw[pos + 2:pos + seg]
        if m in _SOF:
            _need(size is None, "it has more than one frame header")
            _need(len(body) >= 6, "its frame header is too short")
            prec, h, w, comps = struct.unpack(">BHHB", body[:6])
            _need(prec in (8, 12, 16) and comps in (1, 2, 3, 4) and len(body) == 6 + 3 * comps,
                  "its frame header is malformed")
            _need(h > 0, "its frame header gives no height")
            big = _too_big(w, h, lim)
            if big:
                raise _Bad(big)
            size = (w, h)
        pos += seg
        if m == 0xDA:
            _need(size is not None, "it has a scan before any frame header")
            _need(len(body) >= 1 and len(body) == 4 + 2 * body[0], "its scan header is malformed")
            start = pos
            while pos < n:                        # entropy-coded data, to the next real marker
                if raw[pos] == 0xFF and pos + 1 < n and raw[pos + 1] != 0x00 and not (0xD0 <= raw[pos + 1] <= 0xD7):
                    break
                pos += 1
            _need(pos > start, "a scan carries no image data")
            scans += 1
    _need(size is not None, "it has no frame header, so it has no dimensions")
    _need(scans >= 1, "it has no scan, so it carries no image data")
    return size


# ── GIF ──────────────────────────────────────────────────────────────────────────────────────────────
def _gif_subblocks(raw, pos):
    while True:
        _need(pos < len(raw), "a data block runs past the end of the file")
        k = raw[pos]
        pos += 1
        if k == 0:
            return pos
        _need(pos + k <= len(raw), "a data block runs past the end of the file")
        pos += k


def _gif(raw, lim):
    _need(len(raw) >= 13, "it ends inside its screen descriptor")
    w, h, flags = struct.unpack("<HHB", raw[6:11])
    big = _too_big(w, h, lim)
    if big:
        raise _Bad(big)
    pos = 13 + (3 * (2 << (flags & 7)) if flags & 0x80 else 0)
    _need(pos <= len(raw), "its colour table runs past the end of the file")
    images = 0
    while True:
        _need(pos < len(raw), "it ends before its trailer")
        b = raw[pos]
        pos += 1
        if b == 0x3B:
            break
        if b == 0x21:
            _need(pos < len(raw), "an extension runs past the end of the file")
            pos = _gif_subblocks(raw, pos + 1)
        elif b == 0x2C:
            _need(pos + 9 <= len(raw), "an image descriptor runs past the end of the file")
            iw, ih, iflags = struct.unpack("<4xHHB", raw[pos:pos + 9])
            _need(iw > 0 and ih > 0, "an image in it has no size")
            pos += 9 + (3 * (2 << (iflags & 7)) if iflags & 0x80 else 0)
            _need(pos < len(raw), "an image runs past the end of the file")
            _need(1 <= raw[pos] <= 11, "an image has an impossible LZW code size")
            pos = _gif_subblocks(raw, pos + 1)
            images += 1
        else:
            raise _Bad("a block in it has no valid kind")
    _need(images >= 1, "it holds no image")
    return w, h


# ── WebP ─────────────────────────────────────────────────────────────────────────────────────────────
def _webp(raw, lim):
    _need(len(raw) >= 20, "it ends inside its header")
    riff = struct.unpack("<I", raw[4:8])[0]
    _need(riff >= 12 and riff + 8 <= len(raw), "its RIFF size runs past the end of the file")
    end, pos, chunks = riff + 8, 12, []
    while pos < end:
        _need(pos + 8 <= end, "a chunk runs past the end of the file")
        tag, k = raw[pos:pos + 4], struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        _need(pos + 8 + k <= end, "a chunk runs past the end of the file")
        chunks.append((tag, raw[pos + 8:pos + 8 + k]))
        pos += 8 + k + (k & 1)
    _need(chunks, "it holds no chunks")
    tag, body = chunks[0]
    if tag == b"VP8 ":
        return _vp8(body)
    if tag == b"VP8L":
        return _vp8l(body)
    _need(tag == b"VP8X" and len(body) >= 10, "its first chunk is not an image header (VP8, VP8L or VP8X)")
    w = 1 + int.from_bytes(body[4:7], "little")
    h = 1 + int.from_bytes(body[7:10], "little")
    tags = [t for t, _b in chunks[1:]]
    _need(any(t in (b"VP8 ", b"VP8L", b"ANMF") for t in tags), "its extended header carries no image data")
    for t, b in chunks[1:]:
        if t == b"VP8 ":
            _vp8(b)
        elif t == b"VP8L":
            _vp8l(b)
    return w, h


def _vp8(body):
    _need(len(body) >= 10 and body[3:6] == b"\x9d\x01\x2a", "its VP8 frame header is missing its start code")
    _need(not (body[0] & 1), "its VP8 data is not a key frame")
    part = (body[0] | (body[1] << 8) | (body[2] << 16)) >> 5
    _need(10 + part <= len(body), "its VP8 data is cut off")
    w, h = struct.unpack("<HH", body[6:10])
    return w & 0x3FFF, h & 0x3FFF


def _vp8l(body):
    _need(len(body) >= 5 and body[0] == 0x2F, "its VP8L header is missing its signature")
    bits = int.from_bytes(body[1:5], "little")
    _need((bits >> 29) == 0, "its VP8L header has an unknown version")
    _need(len(body) > 5, "its VP8L data is cut off")
    return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)


# ── BMP ──────────────────────────────────────────────────────────────────────────────────────────────
def _bmp(raw, lim):
    _need(len(raw) >= 26, "it ends inside its header")
    fsize, off, hsize = struct.unpack("<I4xII", raw[2:18])
    _need(fsize <= len(raw) or fsize == 0, "its header says the file is longer than it is")
    _need(off < len(raw) and off >= 14 + hsize, "its pixel data starts outside the file")
    if hsize == 12:
        w, h, planes, bpp = struct.unpack("<HHHH", raw[18:26])
        comp = 0
    else:
        _need(len(raw) >= 34, "it ends inside its header")
        w, h, planes, bpp, comp = struct.unpack("<iiHHI", raw[18:34])
    _need(planes == 1 and bpp in (1, 4, 8, 16, 24, 32), "its header names an impossible plane count or bit depth")
    h = abs(h)
    big = _too_big(w, h, lim)
    if big:
        raise _Bad(big)
    if comp in (0, 3, 6):                         # uncompressed rows: every row must be there
        row = ((bpp * w + 31) // 32) * 4
        _need(off + row * h <= len(raw), "its pixel data is cut off")
    else:
        _need(comp in (1, 2, 4, 5), "its header names an unknown compression")
    return w, h


# ── TIFF ─────────────────────────────────────────────────────────────────────────────────────────────
_TIFF_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 16: 8}


def _tiff(raw, lim):
    e = "<" if raw[:2] == b"II" else ">"
    _need(len(raw) >= 8, "it ends inside its header")
    ifd = struct.unpack(e + "I", raw[4:8])[0]
    _need(8 <= ifd and ifd + 2 <= len(raw), "its first image directory is outside the file")
    count = struct.unpack(e + "H", raw[ifd:ifd + 2])[0]
    _need(count > 0 and ifd + 2 + 12 * count + 4 <= len(raw), "its first image directory runs past the end of the file")
    tags = {}
    for i in range(count):
        p = ifd + 2 + 12 * i
        tag, typ, n = struct.unpack(e + "HHI", raw[p:p + 8])
        sz = _TIFF_TYPE_SIZE.get(typ)
        if sz is None:
            continue
        if sz * n <= 4:
            data = raw[p + 8:p + 8 + sz * n]
        else:
            vo = struct.unpack(e + "I", raw[p + 8:p + 12])[0]
            _need(vo + sz * n <= len(raw), "a value in its image directory lies outside the file")
            data = raw[vo:vo + sz * n]
        if typ in (3, 4):
            fmtc = "H" if typ == 3 else "I"
            tags[tag] = list(struct.unpack(e + fmtc * n, data))
    _need(256 in tags and 257 in tags, "its image directory gives no width or length")
    w, h = tags[256][0], tags[257][0]
    big = _too_big(w, h, lim)
    if big:
        raise _Bad(big)
    offs, counts = (tags.get(273), tags.get(279)) if 273 in tags else (tags.get(324), tags.get(325))
    _need(offs and counts and len(offs) == len(counts), "it names no image data (strips or tiles)")
    for o, c in zip(offs, counts):
        _need(o + c <= len(raw), "its image data lies outside the file")
    return w, h
