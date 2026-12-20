"""Select a full CDR render source after the network file has been staged once.

Some 200 MB drawings expand to 750 MB of pixels. VDR's full-resolution raster
export can then be much slower than decoding and resizing those pixels first.
Both paths use the actual page tree, object transforms and off-page bounds.
"""
import struct
import tempfile
import zipfile
import zlib
from pathlib import Path

from cdr_native import _compact, _redirects

_MB = 1024 * 1024


def _heavy_riff(stream):
    """Inspect only the start of a legacy document, without expanding its payload."""
    head = stream.read(128 * 1024)
    if head[:4] != b"RIFF" or head[8:11] != b"CDR":
        return False
    pos = 12
    while pos + 28 <= len(head):
        tag, size, kind, compressed, plain = struct.unpack_from("<4sI4sII", head, pos)
        if tag == b"LIST" and kind == b"cmpr" and size > 16 * _MB:
            return 8 < compressed < size and plain >= 128 * _MB
        pos += 8 + size + (size & 1)
    return False


def _heavy_drawing(path):
    """Use actual bitmap sizes. Large fonts and vector objects need no resampling."""
    try:
        with path.open("rb") as stream:
            if not zipfile.is_zipfile(stream):
                stream.seek(0)
                return _heavy_riff(stream)
            with zipfile.ZipFile(stream) as archive:
                if "content/root.dat" in archive.namelist():
                    root = archive.getinfo("content/root.dat")
                    if root.file_size > 32 * _MB:
                        return False
                    groups = _redirects(archive.read(root))
                    lengths = [n for group in groups.values() for _, n, _ in group]
                    largest = max(lengths, default=0)
                    return largest >= 64 * _MB or (largest >= 4 * _MB and sum(lengths) >= 180 * _MB)
                for member in archive.infolist():
                    if member.filename.lower().endswith("riffdata.cdr"):
                        with archive.open(member) as legacy:
                            return _heavy_riff(legacy)
    except (OSError, EOFError, KeyError, ValueError, RuntimeError, struct.error,
            zipfile.BadZipFile, zlib.error):
        pass
    return False


def preview_sources(path, folder):
    """Yield candidate paths, lazily, for an uncached interactive preview.

    The session owns and removes folder. Never rewrite the source or any existing
    file. As in the indexing pipeline, only compact inputs are safe above 800 MB.
    """
    path = Path(path)
    size = path.stat().st_size
    first = size >= 400_000_000 or (size >= 16 * _MB and _heavy_drawing(path))
    if not first:
        yield path
    try:
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".cdr", delete=False) as temp:
            reduced = Path(temp.name)
        _compact(path, reduced)
    except Exception:
        # Unsupported bitmap planes or malformed archives can still open in VDR.
        pass
    else:
        yield reduced
    if first and size < 800_000_000:
        yield path
