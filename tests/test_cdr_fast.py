import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cdr_fast as fast


def modern_root(*lengths):
    records = bytearray(b"bmpt")
    offset = 0
    for length in lengths:
        records += struct.pack("<4s5I", b"bmp ", 16, 0, length, offset, 0)
        offset += length
    data = b"CDRU" + struct.pack("<4sI", b"LIST", len(records)) + records
    return struct.pack("<4sI", b"RIFF", len(data)) + data


class FastCdrTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        self.path = self.temp / "reduced.cdr"
        self.path.write_bytes(b"drawing")

    def test_modern_single_large_image_and_many_medium_images(self):
        for sizes, expected in (((650_000_000,), True), ((10_000_000,)*22, True),
                                ((1_000_000,)*190, False), ((), False)):
            with self.subTest(sizes=sizes):
                with zipfile.ZipFile(self.path, "w") as z:
                    z.writestr("content/root.dat", modern_root(*sizes))
                self.assertIs(fast._heavy_drawing(self.path), expected)

    def test_riff_streams_with_odd_sized_metadata(self):
        head = struct.pack("<4sI4s", b"RIFF", 205_990_000, b"CDRF")
        meta = struct.pack("<4sI4s", b"vrsn", 3, b"abc\x00")
        payload = struct.pack("<4sI4sIIII", b"LIST", 205_944_306, b"cmpr",
                              205_944_237, 787_499_820, 49, 36)
        raw = head + meta + payload
        self.path.write_bytes(raw)
        self.assertTrue(fast._heavy_drawing(self.path))
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("content/riffData.cdr", raw)
        self.assertTrue(fast._heavy_drawing(self.path))

    def test_light_source_is_opened_lazily_before_any_reduction(self):
        with patch("cdr_fast._compact") as reduce:
            choices = fast.preview_sources(str(self.path), self.temp)
            self.assertEqual(next(choices), self.path)
            reduce.assert_not_called()
            choices.close()
            reduce.assert_not_called()

    def test_large_rasters_prefer_unique_copy_then_fall_back(self):
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_size=206_000_000)), \
             patch("cdr_fast._heavy_drawing",return_value=True), \
             patch("cdr_fast._compact",side_effect=lambda src,dst: dst.write_bytes(b"copy")):
            choices = list(fast.preview_sources(self.path, self.temp))
        self.assertEqual(len(choices),2)
        self.assertEqual(choices[1],self.path)
        self.assertEqual(choices[0].parent,self.temp)
        self.assertEqual(choices[0].read_bytes(),b"copy")
        self.assertEqual(self.path.read_bytes(),b"drawing")

    def test_no_thumbnail_on_unsupported_or_truncated_input(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("previews/page1.png", b"thumbnail")
        self.assertFalse(fast._heavy_drawing(self.path))
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_size=500_000_000)):
            self.assertEqual(list(fast.preview_sources(self.path, self.temp)), [self.path])
        self.path.write_bytes(b"PK\x03\x04truncated")
        self.assertFalse(fast._heavy_drawing(self.path))

    def test_no_unbounded_fallback_on_very_large_documents(self):
        with patch.object(Path,"stat",return_value=SimpleNamespace(st_size=850_000_000)), \
             patch("cdr_fast._compact",side_effect=ValueError("unsupported")):
            self.assertEqual(list(fast.preview_sources(self.path, self.temp)), [])
