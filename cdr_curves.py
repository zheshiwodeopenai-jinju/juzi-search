"""Temporary render-only input for Vectra Draw's unusually expensive CDR curves.

In VDR 0.4.117, file_node_types recomputes handle continuity by walking the
entire path for every node. In a private copy, mark the editing preference as
unspecified. build_path uses the two opcode bits and the close flag, all of
which are preserved, along with every anchor, control point, font and style.
This is never a document for saving or editing.
"""

import os
import shutil
import struct
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

_MB = 1024 * 1024
_UNSPECIFIED = bytes(value | 0x30 for value in range(256))


def _curve_candidates(root):
    """Walk real RIFF records only. Modern CDR has external 16-byte data references."""
    if root[:4] != b"RIFF" or root[8:11] != b"CDR":
        return
    end = 8 + struct.unpack_from("<I", root, 4)[0]
    if end > len(root):
        return
    stack = [(12, end)]
    while stack:
        pos, end = stack.pop()
        while pos + 8 <= end:
            tag, size = struct.unpack_from("<4sI", root, pos)
            data = pos + 8
            pos = data + size
            if pos > end:
                raise ValueError("Incomplete RIFF chunk")
            if tag == b"LIST" and size > 4:
                stack.append((data + 4, pos))
            elif tag == b"loda" and size == 16:
                stream, length, offset = struct.unpack_from("<III", root, data)
                if stream != 0xffffffff and length >= 600 * 9:
                    yield stream, offset, length
            pos += size & 1


def _unset_continuity(buf, at, length):
    if at + length > len(buf):
        return 0
    _, count, offsets, kinds, kind = struct.unpack_from("<5I", buf, at)
    # OBJ_CURVE, 32-bit external-stream records only.
    if kind != 3 or not 1 <= count <= 64 or kinds + 4 * count > length or offsets + 4 * (count + 1) > length:
        return 0
    tags = struct.unpack_from(f"<{count}I", buf, at + kinds)[::-1]
    if 0x1e not in tags:
        return 0
    first, last = struct.unpack_from("<II", buf, at + offsets + 4 * tags.index(0x1e))
    if not 20 <= first < first + 4 <= last <= length:
        return 0
    n = struct.unpack_from("<I", buf, at + first)[0]
    if not 600 <= n <= 1_000_000 or first + 4 + 9 * n > last:
        return 0
    start = at + first + 4 + 8 * n
    buf[start:start + n] = buf[start:start + n].translate(_UNSPECIFIED)
    return n


def _prepare(path, output):
    with zipfile.ZipFile(path) as source:
        entries = source.infolist()
        if len(entries) > 10_000 or sum(i.file_size for i in entries) > 512 * _MB:
            return False
        if (source.getinfo("content/root.dat").file_size > 32 * _MB
                or source.getinfo("content/dataFileList.dat").file_size > _MB):
            return False
        refs = {}
        for stream, offset, size in _curve_candidates(source.read("content/root.dat")):
            refs.setdefault(stream, []).append((offset, size))
        if not any(size >= 36_000 for records in refs.values() for _, size in records):
            return False
        names = source.read("content/dataFileList.dat").decode("utf-8-sig").splitlines()
        changed = {}
        largest = 0
        for stream, records in refs.items():
            if stream >= len(names):
                return False
            name = "content/data/" + names[stream].strip()
            if source.getinfo(name).file_size > 128 * _MB:
                return False
            data = bytearray(source.read(name))
            points = max(_unset_continuity(data, at, length) for at, length in records)
            if points:
                changed[name] = data
                largest = max(largest, points)
        if largest < 4000:
            return False
        # Store entries without recompression. All writes stay in a fresh temp directory.
        with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_STORED) as target:
            for entry in entries:
                if entry.filename in changed:
                    target.writestr(entry.filename, changed[entry.filename])
                else:
                    with source.open(entry) as src, target.open(entry.filename, "w") as dst:
                        shutil.copyfileobj(src, dst, _MB)
        return True


@contextmanager
def render_source(path):
    """Yield a temporary render path, or the unchanged input path for unsupported files."""
    original = os.fspath(path)
    with tempfile.TemporaryDirectory(prefix="cdr-curves-", ignore_cleanup_errors=True) as folder:
        output = Path(folder) / "render.cdr"
        try:
            ready = _prepare(original, output)
        except (OSError, KeyError, ValueError, RuntimeError, zipfile.BadZipFile, struct.error):
            ready = False
        yield str(output) if ready else original
