import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import zipfile

from PIL import Image

import cdr_embedded as emb


def _plane(data, bpp, model=1, palette=b""):
    header = bytearray(b"RI" + bytes(76) + palette)
    struct.pack_into("<I", header, 2, len(header) + len(data))
    struct.pack_into("<9I", header, 10, len(header), model, 1, 1, 2, 1, bpp, 4, len(data))
    return header + data


def _record(ident, color, mask=b""):
    header = bytearray(40)
    header[8:10] = b"UI"
    struct.pack_into("<I", header, 0, ident)
    struct.pack_into("<I", header, 12, 32 + len(color) + len(mask))
    if mask:
        struct.pack_into("<I", header, 24, 32 + len(color))
    return header + color + mask


def _sample(path):
    # First pixel row in these files is the bottom row.
    bgr = _record(3, _plane(b"\xff\0\0\0\0\0\xff\0", 24))
    alpha = _plane(b"\0\0\0\0\xff\0\0\0", 8)
    cmyk = _record(41, _plane(b"\0\0\0\xff\0\0\0\0", 32, 3), alpha)
    pal = struct.pack("<HH", 4, 2) + b"\x00\xff\x00\x00\x00\xff"
    indexed = _record(65, _plane(b"\x01\0\0\0\0\0\0\0", 8, 10, pal))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", emb._MIME)
        archive.writestr("previews/page1.png", bgr)
        archive.writestr("content/data/Bitmaps.dat", bgr + cmyk, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("content/data/data1.dat", indexed)
        archive.writestr("content/data/data2.dat", b"RIFF____CMX1page" + indexed)
        end = archive.start_dir
    path.write_bytes(path.read_bytes()[:end])


class EmbeddedImages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "没有页面布局.cdr"
        _sample(self.path)
        emb._counts.clear()

    def test_no_page_tree_still_returns_embedded_pixels_in_storage_order(self):
        original = self.path.read_bytes()
        self.assertFalse(zipfile.is_zipfile(self.path))
        outputs = {}
        self.assertEqual(emb.read_embedded(self.path, outputs.__setitem__), 3)
        self.assertEqual(list(outputs), [1, 2, 3])
        images = [Image.open(io.BytesIO(data)).convert("RGBA") for data in outputs.values()]
        self.assertEqual(images[0].getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(images[0].getpixel((0, 1)), (0, 0, 255, 255))
        self.assertEqual(images[1].getpixel((0, 0)), (255, 255, 255, 255))
        self.assertEqual(images[1].getpixel((0, 1)), (0, 0, 0, 0))
        self.assertEqual(images[2].getpixel((0, 0)), (0, 255, 0, 255))
        self.assertEqual(original, self.path.read_bytes())

    def test_target_skips_decoding_others(self):
        outputs = {}
        with patch.object(emb, "_png", wraps=emb._png) as encode:
            self.assertEqual(emb.read_embedded(self.path, outputs.__setitem__, 3), 1)
            self.assertEqual(encode.call_count, 1)
            self.assertEqual(list(outputs), [3])
            self.assertEqual(emb.read_embedded(self.path, outputs.__setitem__, 50), 0)

    def test_bad_crc_discards_entire_stream(self):
        raw = bytearray(self.path.read_bytes())
        offset = raw.index(b"content/data/Bitmaps.dat") - 30
        raw[offset + 14] ^= 2
        self.path.write_bytes(raw)
        outputs = {}
        self.assertEqual(emb.read_embedded(self.path, outputs.__setitem__), 1)
        self.assertEqual(Image.open(io.BytesIO(outputs[1])).getpixel((0, 0)), (0, 255, 0))

    def test_truncated_stream_never_returns_partial_image_or_cover(self):
        raw = self.path.read_bytes()
        self.path.write_bytes(raw[:raw.index(b"content/data/data1.dat") - 31])
        sink = Mock()
        self.assertEqual(emb.read_embedded(self.path, sink), 0)
        sink.assert_not_called()
