import io
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest.mock import Mock, patch

import cdr_native as native


def _plane(width, height, pixel):
    stride = (width * len(pixel) + 3) & ~3
    data = bytearray(b"RI" + bytes(76))
    native._set(data, 2, 78 + stride * height)
    native._set(data, 10, 78)
    native._set(data, 14, 3 if len(pixel) == 4 else 1, 1, width, height,
                1, len(pixel) * 8, stride, stride * height)
    return data + (pixel * width).ljust(stride, b"\x00") * height


def _bitmap(width=3200, height=200, mask=True):
    data = bytearray(40)
    native._set(data, 0, 73)
    data += _plane(width, height, b"\x01\x20\x40\x80" if mask else b"\x80\x40\x20")
    if mask:
        native._set(data, 24, len(data) - 8)
        data += _plane(width, height, b"\xe0")
    native._set(data, 12, len(data) - 8)
    return data


def _modern(path):
    blobs = [_bitmap(), _bitmap(80, 10, False)]
    records = bytearray(b"bmpt")
    total = 0
    for blob in blobs:
        records.extend(struct.pack("<4s5I", b"bmp ", 16, 0, len(blob), total, 0))
        total += len(blob)
    body = b"CDRU" + struct.pack("<4sI", b"LIST", len(records)) + records
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as out:
        out.writestr("content/root.dat", struct.pack("<4sI", b"RIFF", len(body)) + body)
        out.writestr("content/dataFileList.dat", "Bitmaps.dat\npage1.dat")
        out.writestr("content/data/Bitmaps.dat", b"".join(blobs))
        out.writestr("content/data/page1.dat", "页外文字")
        out.writestr("previews/page1.png", "not used")


class NativeCdrTests(unittest.TestCase):
    def test_external_stream_mask_relocation_and_text(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "原稿.cdr"
            output = Path(temp) / "temp.cdr"
            _modern(path)
            before = path.read_bytes()
            native._compact(path, output)
            self.assertEqual(before, path.read_bytes())
            with zipfile.ZipFile(output) as archive:
                self.assertNotIn("previews/page1.png", archive.namelist())
                self.assertEqual(archive.read("content/data/page1.dat").decode(), "页外文字")
                refs = native._redirects(archive.read("content/root.dat"))[0]
                data = archive.read("content/data/Bitmaps.dat")
                self.assertEqual(refs[1][0], refs[0][1])
                self.assertEqual(len(data), refs[1][0] + refs[1][1])
                self.assertEqual(native._number(data, 0), 73)
                self.assertEqual(native._number(data, 62), 3000)
                self.assertEqual(data[118:122], b"\x01\x20\x40\x80")
                mask = native._number(data, 24) + 8
                self.assertEqual(data[mask:mask + 2], b"RI")
                self.assertEqual(native._number(data, mask + 22), 3000)
                self.assertEqual(data[mask + 78], 224)

    def test_compressed_bitmap_table(self):
        bmp = _bitmap(mask=False)
        raw = struct.pack("<4sI4s4sI", b"LIST", 0, b"bmpt", b"bmp ", 1) + bmp
        pool = struct.pack("<II", len(raw) - 8, len(bmp))
        first, second = (b"CPng\x01\x00\x04\x00" + zlib.compress(d) for d in (raw, pool))
        data = struct.pack("<4I", len(first), len(raw), len(second), len(pool)) + first + second
        table = native._legacy_bitmaps(io.BytesIO(data), len(data) + 4)
        self.assertEqual(table[8:16], b"bmptbmp ")
        self.assertEqual(native._number(table, 4), len(table) - 8)
        self.assertEqual(native._number(table, 16), len(table) - 20)
        self.assertEqual(native._number(table, 20 + 62), 3000)

    def test_original_never_sent_to_editor_and_temp_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "原稿.cdr"
            _modern(path)
            sink = Mock()
            with patch("cdr_reader.read_cdr", return_value=([(2, "正文")], "")) as reader:
                self.assertEqual(native.read_native(path, sink), ([(2, "正文")], ""))
                used = Path(reader.call_args.args[0])
                self.assertNotEqual(path, used)
                self.assertFalse(used.exists())
                self.assertEqual(reader.call_args.kwargs, {"full_sink": sink})

    def test_corrupt_document_not_replaced_by_thumbnail(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "损坏.cdr"
            with zipfile.ZipFile(path, "w") as out:
                out.writestr("previews/page1.png", b"thumbnail")
            sink = Mock()
            pages, note = native.read_native(path, sink)
            self.assertEqual(pages, [])
            self.assertTrue(note)
            sink.assert_not_called()
