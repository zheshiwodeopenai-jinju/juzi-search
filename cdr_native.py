"""Build a compact private CDR for layout rendering, without changing the source.

Only embedded pixel planes are scaled. Geometry, page offsets, text and object
references are preserved, including off-page artwork. No thumbnail is consumed.
"""
from __future__ import annotations

import math
import shutil
import struct
import tempfile
import threading
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path

_MB = 1024 * 1024
_LIMIT = 380 * _MB
_guard = threading.Lock()


def _read(stream, size):
    if not 0 <= size <= _LIMIT:
        raise ValueError("数据块超限")
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("位图数据不完整")
    return data


def _number(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def _set(data, offset, *values):
    struct.pack_into("<" + "I" * len(values), data, offset, *values)


def _plane(stream, header, width, height, out_width, out_height):
    """Resample bottom-up BGR/CMYK or alpha rows in bounded strips."""
    import cv2
    import numpy as np

    if (header[:2] != b"RI" or _number(header, 10) != 78 or
            (_number(header, 22), _number(header, 26)) != (width, height)):
        raise ValueError("不支持的内嵌图像格式")
    bits = _number(header, 34)
    if bits not in (8, 24, 32):
        raise ValueError("不支持的内嵌图像位深")
    channels = bits // 8
    stride = (width * channels + 3) & ~3
    out_stride = (out_width * channels + 3) & ~3
    if _number(header, 42) != stride * height:
        raise ValueError("位图行宽异常")
    target = bytearray(out_stride * out_height)
    rows = max(1, min(128, 16 * _MB * out_height // (height * stride)))
    y = 0
    for pos in range(0, out_height, rows):
        end = min(pos + rows, out_height)
        next_y = round(end * height / out_height)
        pixels = _read(stream, (next_y - y) * stride)
        block = np.frombuffer(pixels, np.uint8).reshape(-1, stride)[:, :width * channels]
        block = block.reshape(next_y - y, width, channels)
        scaled = cv2.resize(block, (out_width, end - pos), interpolation=cv2.INTER_AREA)
        out = np.frombuffer(target, np.uint8, offset=pos * out_stride,
                            count=(end - pos) * out_stride).reshape(-1, out_stride)
        out[:, :out_width * channels] = scaled.reshape(end - pos, -1)
        y = next_y
    _set(header, 2, 78 + len(target))
    _set(header, 22, out_width, out_height)
    _set(header, 38, out_stride, len(target))
    return header + target


def _bitmap(stream, length, factor):
    if length < 512 * 1024:
        return _read(stream, length)
    header = bytearray(_read(stream, 118))
    width, height = struct.unpack_from("<II", header, 62)
    if not (0 < width <= 200_000 and 0 < height <= 200_000):
        raise ValueError("内嵌位图尺寸异常")
    scale = min(1, 3000 / max(width, height), 1 / factor if length >= 4 * _MB else 1)
    if scale == 1 or _number(header, 74) not in (24, 32):
        return header + _read(stream, length - 118)
    dims = (width, height, max(1, round(width * scale)), max(1, round(height * scale)))
    mask = _number(header, 24)
    used = 118 + _number(header, 82)
    if used > length or (mask and mask + 8 != used):
        raise ValueError("不支持的位图蒙版偏移")
    data = header[:40] + _plane(stream, header[40:], *dims)
    if mask:
        _set(data, 24, len(data) - 8)
        alpha = bytearray(_read(stream, 78))
        used += 78 + _number(alpha, 42)
        if used > length or _number(alpha, 34) != 8:
            raise ValueError("不支持的透明蒙版")
        data.extend(_plane(stream, alpha, *dims))
    data.extend(_read(stream, length - used))
    _set(data, 12, len(data) - 8)
    return data


def _redirects(root):
    """Find bitmap payloads in the external streams of a version 16+ CDR."""
    offsets = defaultdict(list)
    pos = 12
    while pos + 12 <= len(root):
        size = _number(root, pos + 4)
        end = pos + 8 + size
        if root[pos:pos + 4] == b"LIST" and root[pos + 8:pos + 12] == b"bmpt":
            cursor = pos + 12
            while cursor + 8 <= end:
                n = _number(root, cursor + 4)
                if root[cursor:cursor + 4] == b"bmp " and n == 16:
                    index, length, offset = struct.unpack_from("<III", root, cursor + 8)
                    offsets[index].append((offset, length, cursor + 12))
                cursor += 8 + n + (n & 1)
        pos = end + (size & 1)
    return offsets


def _external(archive, target):
    root_path, list_path = "content/root.dat", "content/dataFileList.dat"
    if archive.getinfo(root_path).file_size > 32 * _MB or archive.getinfo(list_path).file_size > _MB:
        raise ValueError("文档目录过大")
    root = bytearray(archive.read(root_path))
    streams = archive.read(list_path).decode("utf-8-sig").splitlines()
    refs = _redirects(root)
    if not refs:
        raise ValueError("未找到可缩小的内嵌位图")
    factor = max(1, math.sqrt(sum(n for rows in refs.values() for _, n, _ in rows) / (140 * _MB)))
    groups = {"content/data/" + streams[k].strip(): sorted(rows) for k, rows in refs.items()}
    with zipfile.ZipFile(target, "w") as result:
        for info in archive.infolist():
            name = info.filename
            if name == root_path or name.startswith("previews/") or info.is_dir():
                continue
            if result.fp.tell() >= _LIMIT:
                raise ValueError("精简文档仍过大")
            if name not in groups:
                if info.file_size > _LIMIT - result.fp.tell():
                    raise ValueError("其他文档资源过大")
                result.writestr(name, archive.read(info))
                continue
            with archive.open(info) as source, result.open(name, "w") as dest:
                cursor = output = 0
                for offset, length, pos in groups[name]:
                    if offset != cursor:
                        raise ValueError("不支持的混合位图流")
                    reduced = _bitmap(source, length, factor)
                    _set(root, pos, len(reduced), output)
                    dest.write(reduced)
                    cursor += length
                    output += len(reduced)
                if cursor != info.file_size:
                    raise ValueError("位图流包含其他数据")
        result.writestr(root_path, root)


class _Inflate:
    """Read the embedded compressed bitmap table without retaining its expansion."""
    def __init__(self, source, size):
        self.source, self.remaining = source, size
        self.decoder = zlib.decompressobj()

    def read(self, count):
        result = bytearray()
        while len(result) < count and not self.decoder.eof:
            block = self.decoder.unconsumed_tail
            if not block:
                if not self.remaining:
                    break
                block = _read(self.source, min(_MB, self.remaining))
                self.remaining -= len(block)
            result.extend(self.decoder.decompress(block, count - len(result)))
        return result


def _legacy_bitmaps(source, size):
    """Turn an old LIST cmpr bitmap table into a standard uncompressed LIST bmpt."""
    first, plain, second, pool_len = struct.unpack("<4I", _read(source, 16))
    if first < 8 or second < 8 or size != first + second + 20 or pool_len > 16 * _MB:
        raise ValueError("不支持的压缩位图表")
    start = source.tell()
    if _read(source, 8)[:4] != b"CPng":
        raise ValueError("位图表压缩格式异常")
    source.seek(start + first + 8)
    pool = _read(_Inflate(source, second - 8), pool_len)
    source.seek(start + 8)
    table = _Inflate(source, first - 8)
    head = _read(table, 12)
    if head[:4] != b"LIST" or head[8:] != b"bmpt" or _number(pool, _number(head, 4) * 4) + 8 != plain:
        raise ValueError("未找到独立压缩位图表")
    output = bytearray(b"LIST\0\0\0\0bmpt")
    consumed = 12
    factor = max(1, math.sqrt(plain / (140 * _MB)))
    while consumed < plain:
        tag, index = struct.unpack("<4sI", _read(table, 8))
        length = _number(pool, index * 4)
        body = _bitmap(table, length, factor) if tag == b"bmp " else _read(table, length)
        if length & 1:
            _read(table, 1)
        if len(output) + len(body) > _LIMIT:
            raise ValueError("精简文档仍过大")
        output.extend(struct.pack("<4sI", tag, len(body)))
        output.extend(body)
        if len(body) & 1:
            output.append(0)
        consumed += 8 + length + (length & 1)
    if consumed != plain:
        raise ValueError("压缩位图表不完整")
    _set(output, 4, len(output) - 8)
    return output


def _legacy(source, target):
    header = _read(source, 12)
    if header[:4] != b"RIFF" or header[8:11] != b"CDR":
        raise ValueError("非标准 CDR 文件")
    with target.open("wb") as out:
        out.write(header)
        while chunk := source.read(8):
            tag, size = struct.unpack("<4sI", chunk)
            offset = source.tell()
            if tag == b"LIST" and size > 16 * _MB and _read(source, 4) == b"cmpr":
                out.write(_legacy_bitmaps(source, size))
            else:
                source.seek(offset)
                out.write(chunk)
                out.write(_read(source, size + (size & 1)))
            source.seek(offset + size + (size & 1))
            if out.tell() > _LIMIT:
                raise ValueError("精简文档仍过大")
        length = out.tell()
        out.seek(4)
        out.write(struct.pack("<I", length - 8))


def _compact(path, target):
    if not zipfile.is_zipfile(path):
        with open(path, "rb") as source:
            _legacy(source, target)
        return
    with zipfile.ZipFile(path) as archive:
        if "content/root.dat" in archive.namelist():
            _external(archive, target)
            return
        member = next(x for x in archive.infolist() if x.filename.lower().endswith("riffdata.cdr"))
        if member.file_size > 4 * 1024 * _MB:
            raise ValueError("文档数据过大")
        # Legacy CPng size pools occur after the payload. Spool compressed data
        # locally so seeking the size table does not fetch the network file twice.
        with tempfile.TemporaryFile(dir=target.parent) as source, archive.open(member) as raw:
            shutil.copyfileobj(raw, source, 4 * _MB)
            source.seek(0)
            _legacy(source, target)


def read_native(path, full_sink):
    """Return native text and stream full-page renders from the compact copy."""
    from cdr_reader import read_cdr
    try:
        with _guard, tempfile.TemporaryDirectory(prefix="design-render-") as folder:
            target = Path(folder) / "drawing.cdr"
            _compact(path, target)
            return read_cdr(str(target), full_sink=full_sink)
    except ValueError as exc:
        return [], f"大图读取失败，{exc}"
    except Exception:
        return [], "无法读取此 CDR 的全幅图像"
