import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from struct import pack
from unittest.mock import Mock

import pymupdf
from PIL import Image

from ai_reader import NO_PDF, read_ai


class AiReaderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "测试画册.AI"

    def _artwork(self):
        with pymupdf.open() as doc:
            doc.new_page(width=200, height=100).insert_text((20, 40), "北京招牌", fontname="china-s")
            doc.new_page()
            page = doc.new_page(width=60000, height=20000)
            page.draw_rect((0, 0, 6000, 6000), fill=(1, 0, 0))
            page.draw_rect((55000, 16000, 60000, 20000), fill=(0, 1, 0))
            page.set_rotation(90)
            doc.new_page().insert_text((20, 40), "Adobe Illustrator - PDF")
            self.path.write_bytes(doc.tobytes())

    def test_multiple_full_artboards_and_text(self):
        self._artwork()
        original, images = self.path.read_bytes(), {}
        pages, note = read_ai(str(self.path), images.__setitem__)
        self.assertEqual(note, "")
        self.assertEqual(pages, [(1, "北京招牌"), (4, "Adobe Illustrator - PDF")])
        self.assertEqual(list(images), [1, 3, 4])
        with Image.open(BytesIO(images[1])) as image:
            self.assertEqual(image.size, (3072, 1536))
        with Image.open(BytesIO(images[3])) as image:
            self.assertEqual(image.size, (1024, 3072))
            self.assertEqual(image.getpixel((1000, 20)), (255, 0, 0))
            self.assertEqual(image.getpixel((20, 3000)), (0, 255, 0))
        self.assertEqual(original, self.path.read_bytes())

    def test_preview_one_vector_artboard(self):
        self._artwork()
        images = {}
        self.assertEqual(read_ai(self.path, images.__setitem__, target=3), ([], ""))
        self.assertEqual(list(images), [3])
        self.assertIn("没有第 5 个画板", read_ai(self.path, images.__setitem__, target=5)[1])
        self.assertEqual(list(images), [3])

    def test_placeholder_never_sent_to_ocr_or_image_index(self):
        callback = Mock()
        for text, font in [
            ("This is an Adobe® Illustrator® File that was saved\nwithout PDF Content.", "helv"),
            ("此 Adobe Illustrator 文件在存储时未包含 PDF 内容。", "china-s"),
            ("這個 Adobe Illustrator 檔案儲存時沒有包含 PDF 內容。", "china-t"),
        ]:
            with self.subTest(text=text), pymupdf.open() as doc:
                doc.new_page().insert_text((20, 40), text, fontname=font)
                self.path.write_bytes(doc.tobytes())
                self.assertEqual(read_ai(self.path, callback), ([], NO_PDF))
        callback.assert_not_called()

    def test_partial_failure_does_not_discard_native_text_or_later_artboards(self):
        self._artwork()
        sink = Mock(side_effect=[ValueError(), None, None])
        pages, note = read_ai(self.path, sink)
        self.assertIn("第 1 个画板", note)
        self.assertEqual([n for n, _ in pages], [1, 4])
        self.assertEqual([call.args[0] for call in sink.call_args_list], [1, 3, 4])

    def test_legacy_native_text_excludes_preview_and_embedded_document(self):
        eps = (b"%!PS-Adobe-3.0 EPSF-3.0\r%%Creator: Adobe Illustrator\r"
               b"%%BeginProlog\r(Internal) show\r%%EndProlog\r"
               b"%%BeginPreview: 10 10 1 10\r(Preview) show\r%%EndPreview\r"
               b"%%Page: one 1\r(Title \\(A\\)\\041) Tx\r"
               b"%%BeginDocument: artwork.eps\r(Embedded) Tj\r%%EndDocument\r"
               b"%%Page: two 2\r<FEFF53174EAC> Tj\r%%EOF\r")
        sink = Mock()
        for data in [eps, pack("<4sII", b"\xc5\xd0\xd3\xc6", 30, len(eps)) + bytes(18) + eps + b"(WMF) show"]:
            self.path.write_bytes(data)
            pages, note = read_ai(self.path, sink)
            self.assertEqual(pages, [(1, "Title (A)!"), (2, "北京")])
            self.assertIn("旧版 AI/EPS", note)
            self.assertEqual(read_ai(self.path, sink, target=2)[0], [(2, "北京")])
        sink.assert_not_called()

    def test_unreadable_artwork(self):
        sink = Mock()
        for data in (b"", b"%!PS-Adobe-3.0 EPSF-3.0\n%%EOF", b"%PDF- bad", b"\xc5\xd0\xd3\xc6"):
            self.path.write_bytes(data)
            pages, note = read_ai(self.path, sink)
            self.assertEqual(pages, [])
            self.assertTrue(note)
        with pymupdf.open() as doc:
            doc.new_page().insert_text((10, 30), "private")
            self.path.write_bytes(doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                                              owner_pw="owner", user_pw="user"))
        self.assertIn("密码", read_ai(self.path, sink)[1])
        sink.assert_not_called()


if __name__ == "__main__":
    unittest.main()
