"""Recover independent embedded bitmaps from CDR ZIP members with no page tree.

An image ordinal is a position in the sequence of readable resources, never
a page or an inferred layout. Do not use these images to reconstruct a page.
"""
import mmap
import os
import re
import struct
import zlib
from pathlib import Path

from cdr_native import _number, _plane

_HEADER = struct.Struct("<4s5H3I2H")
_RESOURCE = re.compile(rb"content/data/(?:Bitmaps|data[0-9]+)\.dat", re.I)
_MIME = b"application/x-vnd.corel.zcf.draw.document+zip"
_MB = 1024 * 1024
_EDGE = 1800
_counts = {}


def _members(source):
    """Follow exact local-header lengths, never scan for arbitrary byte signatures."""
    size = os.fstat(source.fileno()).st_size
    offset = 0
    while offset + _HEADER.size <= size:
        source.seek(offset)
        fields = _HEADER.unpack(source.read(_HEADER.size))
        marker, _, flags, method, _, _, crc, packed, original, n, extra = fields
        if marker != b"PK\x03\x04" or flags & 9 or not 0 < n <= 4096:
            break  # encrypted or descriptor-based entries have no reliable local sizes
        name = source.read(n)
        source.seek(extra, 1)
        end = source.tell() + packed
        if end > size:
            break
        if offset == 0:
            if (name != b"mimetype" or method != 0 or packed != len(_MIME) or
                    original != packed or crc != zlib.crc32(_MIME) or source.read(packed) != _MIME):
                break
        elif (_RESOURCE.fullmatch(name) and method in (0, 8) and
              118 <= original <= 2 * 1024 * _MB and packed):
            yield name, method, crc, packed, original
        offset = end


def _verified(source, block, method, expected, packed, size):
    """Authenticate the declared lengths and ZIP CRC before exposing any pixels."""
    decoder = zlib.decompressobj(-15) if method == 8 else None
    crc = 0
    while packed:
        data = source.read(min(packed, 4 * _MB))
        if not data:
            return False
        packed -= len(data)
        while data:
            chunk = decoder.decompress(data, 4 * _MB) if decoder else data
            if block.tell() + len(chunk) > size:
                return False
            block.write(chunk)
            crc = zlib.crc32(chunk, crc)
            if decoder and decoder.unused_data:
                return False
            data = decoder.unconsumed_tail if decoder else b""
    return (decoder is None or decoder.eof) and block.tell() == size and crc == expected


def _records(block):
    """Validate Corel UI bitmap records and their bottom-up RI pixel planes."""
    offset = 0
    while offset + 118 <= len(block):
        d = block[offset:offset + 118]
        if d[8:10] != b"UI" or d[40:42] != b"RI":
            break  # non-image member or unknown alignment
        length = _number(d, 12) + 8
        if length < 118 or offset + length > len(block):
            break
        pos = offset
        offset += length
        model, _, width, height, _, bpp, stride, size = struct.unpack_from("<8I", d, 54)
        if not 0 < width <= 200000 or not 0 < height <= 200000:
            continue
        if (model, bpp) not in {(1, 24), (1, 32), (3, 32), (10, 8), (5, 8), (6, 8)}:
            continue
        header = _number(d, 50)
        if (stride != (width * bpp + 31) // 32 * 4 or size != stride * height
                or _number(d, 42) != header + size or 40 + header + size > length):
            continue
        if model == 10:
            if not 85 <= header <= 850 or width * height > 64_000_000:
                continue
            colors = struct.unpack_from("<H", block, pos + 120)[0]
            if header != 82 + colors * 3:
                continue
        elif header != 78:
            continue
        mask = _number(d, 24)
        if mask:
            at = pos + mask + 8
            mh = block[at:at + 78]
            raw = ((width + 3) & ~3) * height
            if (mask + 8 != 40 + header + size or at + 78 + raw > offset or
                    mh[:2] != b"RI" or _number(mh, 10) != 78 or _number(mh, 34) != 8 or
                    _number(mh, 42) != raw or struct.unpack_from("<II", mh, 22) != (width, height)):
                continue
        yield pos, width, height, model, bpp, header, mask


def _png(block, record):
    from io import BytesIO
    from PIL import Image

    pos, width, height, model, bits, header, mask = record
    scale = min(1, _EDGE / max(width, height))
    shape = max(1, round(width * scale)), max(1, round(height * scale))

    def plane(at, mode, raw):
        block.seek(at)
        pixels = _plane(block, bytearray(block.read(78)), width, height, *shape)
        return Image.frombytes(mode, shape, bytes(pixels[78:]), "raw", raw, _number(pixels, 38), -1)

    if model == 10:  # indexed BGR palette follows the 78-byte RI header
        start = pos + 40 + header
        stride = (width + 3) & ~3
        image = Image.frombytes("P", (width, height), block[start:start + stride * height],
                                "raw", "P", stride, -1)
        image.putpalette(block[pos + 122:start], rawmode="BGR")
        image = image.convert("RGB").resize(shape, Image.Resampling.BOX)
    elif model == 3:
        image = plane(pos + 40, "CMYK", "CMYK").convert("RGB")
    elif bits == 8:
        image = plane(pos + 40, "L", "L").convert("RGB")
    else:
        image = plane(pos + 40, "RGB", "BGR" if bits == 24 else "BGRX")
    if mask:
        image.putalpha(plane(pos + mask + 8, "L", "L"))
    result = BytesIO()
    image.save(result, "PNG", compress_level=1)
    return result.getvalue()


def read_embedded(path, sink, target=0):
    """Call sink(ordinal, png) for verified images in file order, return callback count.

    For a positive target, decode only that image. Cached counts can skip earlier
    streams but cannot bypass validation of the stream containing the requested item.
    """
    if target < 0:
        return 0
    count = sent = 0
    with Path(path).open("rb") as source:
        for member in _members(source):
            name, method, crc, packed, size = member
            if target and member in _counts and count + _counts[member] < target:
                count += _counts[member]
                continue
            with mmap.mmap(-1, size) as block:
                try:
                    if not _verified(source, block, method, crc, packed, size):
                        continue
                except zlib.error:
                    continue
                records = list(_records(block))
                if len(_counts) >= 128:
                    _counts.clear()
                _counts[member] = len(records)
                for record in records:
                    count += 1
                    if target and target != count:
                        continue
                    sink(count, _png(block, record))
                    sent += 1
                    if target:
                        return sent
    return sent
