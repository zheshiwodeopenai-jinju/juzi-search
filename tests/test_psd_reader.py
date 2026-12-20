"""Synthetic PSD documents only. No installed Photoshop or external data needed."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

import psd_reader
from psd_tools import PSDImage
from psd_tools.constants import Compression, Resource, Tag
from psd_tools.psd.descriptor import Descriptor, DescriptorBlock, Double, String
from psd_tools.psd.layer_and_mask import LayerInfo
from psd_tools.psd.tagged_blocks import TaggedBlocks


def make_artboards(path, merged=True):
    doc = PSDImage.new("RGB", (240, 80))
    for n, (color, text) in enumerate([("red", "设计一\r中文"), ("blue", "画板二")]):
        layer = doc.create_pixel_layer(Image.new("RGB", (120, 80), color), left=n * 120)
        layer.tagged_blocks.set_data(Tag.TYPE_TOOL_OBJECT_SETTING, text_version=50,
                                     text_data=DescriptorBlock({b"Txt ": String(text)}))
        group = doc.create_group([layer])
        rect = Descriptor({k: Double(v) for k, v in zip(
            (b"Left", b"Top ", b"Rght", b"Btom"), (120 * n, 0, 120 * (n + 1), 80))})
        group.tagged_blocks.set_data(Tag.ARTBOARD_DATA1, {b"artboardRect": rect})
    hidden = doc.create_pixel_layer(Image.new("RGB", (120, 80), "yellow"))
    hidden.tagged_blocks.set_data(Tag.TYPE_TOOL_OBJECT_SETTING, text_version=50,
                                  text_data=DescriptorBlock({b"Txt ": String("隐藏文字")}))
    doc.create_group([hidden]).visible = False
    doc.image_resources.get_data(Resource.VERSION_INFO).has_composite = merged
    doc.save(path)


class TestPSDReader(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "中文画稿.PSD"
        self.images = {}

    def read(self, target=0):
        def sink(number, png):
            with Image.open(BytesIO(png)) as im:
                self.assertEqual(im.format, "PNG")
                self.images[number] = im.convert("RGB")
        return psd_reader.read_psd(self.path, sink, target)

    def test_document_and_boards_with_visible_text(self):
        make_artboards(self.path)
        original = self.path.read_bytes()
        pages, note = self.read()
        self.assertFalse(note)
        self.assertEqual(pages, [(1, "设计一\n中文\n画板二"), (2, "设计一\n中文"), (3, "画板二")])
        self.assertEqual(self.images[1].size, (240, 80))
        self.assertEqual(self.images[2].size, (120, 80))
        self.assertEqual(self.images[2].getpixel((30, 30)), (255, 0, 0))
        self.assertEqual(self.images[3].getpixel((30, 30)), (0, 0, 255))
        self.assertEqual(original, self.path.read_bytes())

    def test_single_board_and_missing_target(self):
        make_artboards(self.path)
        self.assertEqual(self.read(3), ([(3, "画板二")], ""))
        self.assertEqual(list(self.images), [3])
        pages, note = self.read(4)
        self.assertFalse(pages)
        self.assertTrue(note)
        self.assertEqual(list(self.images), [3])

    @patch.object(psd_reader, "_STREAM_FILE", 0)
    def test_large_layered_document_skips_layer_pixels(self):
        make_artboards(self.path)
        with patch.object(PSDImage, "open", side_effect=AssertionError("eager read")):
            self.assertEqual(self.read(2), ([(2, "设计一\n中文")], ""))
        self.assertEqual(self.images[2].getpixel((30, 30)), (255, 0, 0))

    def test_no_merged_data_blends_layers_and_warns(self):
        make_artboards(self.path, merged=False)
        pages, note = self.read()
        self.assertEqual(len(pages), 3)
        self.assertIn("重建", note)
        self.assertEqual(self.images[1].getpixel((180, 30)), (0, 0, 255))

    def test_optional_effects_missing_uses_visible_pixels(self):
        make_artboards(self.path, merged=False)
        with patch.object(PSDImage, "composite", side_effect=ImportError("optional effects")):
            pages, note = self.read(1)
        self.assertEqual(len(pages), 1)
        self.assertTrue(note)
        self.assertEqual(self.images[1].getpixel((40, 30)), (255, 0, 0))
        self.assertEqual(self.images[1].getpixel((180, 30)), (0, 0, 255))

    def test_matted_cmyk_size_and_color(self):
        # Stored PSD channel values are inverted. This is 100% cyan.
        PSDImage.new("CMYK", (4096, 128), color=(0, 255, 255, 255)).save(self.path)
        for limit in (0, 100_000_000):
            with self.subTest(limit=limit), patch.object(psd_reader, "_STREAM_FILE", limit):
                self.assertEqual(self.read(), ([(1, "")], ""))
                self.assertEqual(self.images[1].size, (3072, 96))
                self.assertEqual(self.images[1].getpixel((10, 10)), (0, 255, 255))

    @patch.object(psd_reader, "_STREAM_PIXELS", 0)
    def test_rle_grayscale_and_16bit(self):
        for depth in (8, 16):
            with self.subTest(depth=depth):
                doc = PSDImage.new("L", (32, 64), depth=depth)
                data = doc._record.image_data
                data.compression = Compression.RLE
                data.set_data([bytes([194]) * (32 * 64 * depth // 8)], doc._record.header)
                doc.save(self.path)
                self.assertEqual(self.read(), ([(1, "")], ""))
                self.assertEqual(self.images[1].getpixel((12, 14)), (194, 194, 194))

    @patch.object(psd_reader, "_STREAM_PIXELS", 0)
    def test_16bit_layer_records_in_additional_info(self):
        doc = PSDImage.new("RGB", (40, 40), depth=16)
        layer = doc.create_pixel_layer(Image.new("RGB", (40, 40), "red"))
        layer.tagged_blocks.set_data(Tag.TYPE_TOOL_OBJECT_SETTING, text_version=50,
                                     text_data=DescriptorBlock({b"Txt ": String("汉字")}))
        doc.save(self.path)
        # Photoshop stores the layer table inside Lr16 on 16-bit designs.
        section = doc._record.layer_and_mask_information
        info, section.layer_info = section.layer_info, LayerInfo()
        section.tagged_blocks = TaggedBlocks()
        section.tagged_blocks.set_data(Tag.LAYER_16, info.layer_count, info.layer_records,
                                       info.channel_image_data)
        with self.path.open("wb") as fp:
            doc._record.write(fp)
        self.assertEqual(self.read(), ([(1, "汉字")], ""))

    def test_no_merged_data_or_layers(self):
        doc = PSDImage.new("RGB", (64, 64))
        doc.image_resources.get_data(Resource.VERSION_INFO).has_composite = False
        doc.save(self.path)
        _, note = self.read()
        self.assertIn("最大兼容性", note)
        self.assertFalse(self.images)

    def test_bad_data(self):
        self.path.write_bytes(b"8BPS\0")
        pages, note = self.read()
        self.assertFalse(pages)
        self.assertTrue(note)
        self.assertFalse(self.images)


if __name__ == "__main__":
    unittest.main()
