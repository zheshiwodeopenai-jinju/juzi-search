import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import pymupdf
from PIL import Image, ImageDraw, ImageFont

from pdf_reader import _render, ocr_available, ocr_image, read_pdf


def poster_png():
    image = Image.new("RGB", (1000, 500), "white")
    font = ImageFont.truetype("msyh.ttc", 72)
    ImageDraw.Draw(image).text((80, 160), "星辰广告传媒 设计 2026", font=font, fill="black")
    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


class PdfReaderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "客户原稿.pdf")

    def test_native_text_keeps_page_numbers_and_never_uses_ocr(self):
        with pymupdf.open() as doc:
            for word in ("昆明画册", "北京招牌"):
                doc.new_page().insert_text((30, 50), word, fontname="china-s")
                doc.new_page()  # Blank reverse sides do not need recognition.
            doc.save(self.path)
        before = Path(self.path).read_bytes()
        callback = Mock()
        self.assertEqual(read_pdf(self.path, callback), ([(1, "昆明画册"), (3, "北京招牌")], ""))
        callback.assert_not_called()
        self.assertEqual(before, Path(self.path).read_bytes())

    def test_partial_ocr_failure_preserves_other_pages_and_captions(self):
        with pymupdf.open() as doc:
            img = poster_png()
            doc.new_page().insert_text((10, 40), "Cover")
            for i in range(2):
                page = doc.new_page(width=1000, height=500)
                page.insert_image(page.rect, stream=img)
                if i == 1:
                    page.insert_text((10, 40), "Caption")
            doc.save(self.path)
        callback = Mock(side_effect=[RuntimeError("图片识别失败"), "传媒"])
        pages, warning = read_pdf(self.path, callback)
        self.assertEqual(pages, [(1, "Cover"), (3, "Caption\n传媒")])
        self.assertIn("第 2 页", warning)
        self.assertEqual(callback.call_count, 2)

    def test_preview_stream_skips_blanks_and_reuses_ocr_render(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((30, 50), "Cover")
            doc.new_page()
            page = doc.new_page(width=1000, height=500)
            page.insert_image(page.rect, stream=poster_png())
            doc.save(self.path)
        callback = Mock(return_value="海报")
        images = {}
        with patch("pdf_reader._render", wraps=_render) as render:
            result = read_pdf(self.path, callback, image_sink=images.__setitem__)
        self.assertEqual(result, ([(1, "Cover"), (3, "海报")], ""))
        self.assertEqual(render.call_count, 2)
        self.assertEqual(list(images), [1, 3])
        self.assertIs(images[3], callback.call_args.args[0])
        with Image.open(BytesIO(images[1])) as img:
            self.assertAlmostEqual(max(img.size), 720, delta=1)

    def test_failed_render_or_sink_keeps_native_text_and_remaining_pages(self):
        with pymupdf.open() as doc:
            for word in ("Cover", "Back"):
                doc.new_page().insert_text((30, 50), word)
            doc.save(self.path)
        for failure in ("render", "sink"):
            sink = Mock(side_effect=[RuntimeError(), None] if failure == "sink" else None)
            with patch("pdf_reader._render",
                       side_effect=[RuntimeError(), b"image"] if failure == "render" else None,
                       wraps=_render):
                pages, warning = read_pdf(self.path, image_sink=sink)
            self.assertEqual(pages, [(1, "Cover"), (2, "Back")])
            self.assertIn("第 1 页", warning)
            self.assertEqual(sink.call_args.args[0], 2)

    def test_huge_vector_page_has_bounded_render(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=60_000, height=10_000)
            page.draw_rect((10, 10, 150, 150), fill=(0, 0, 0))
            doc.save(self.path)
        callback = Mock(return_value="转曲字")
        self.assertEqual(read_pdf(self.path, callback), ([(1, "转曲字")], ""))
        with Image.open(BytesIO(callback.call_args.args[0])) as image:
            self.assertLessEqual(max(image.size), 1921)

    def test_unreadable_files(self):
        Path(self.path).write_bytes(b"%PDF- broken")
        self.assertTrue(read_pdf(self.path)[1])
        with pymupdf.open() as doc:
            doc.new_page().insert_text((10, 30), "protected")
            doc.save(self.path, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                     owner_pw="owner", user_pw="user")
        self.assertIn("密码", read_pdf(self.path)[1])

    @unittest.skipUnless(ocr_available(), "本机没有离线识别模型")
    def test_real_chinese_scan(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=500, height=250)
            page.insert_image(page.rect, stream=poster_png())
            doc.save(self.path)
        self.assertIn("OCR", read_pdf(self.path)[1])
        pages, warning = read_pdf(self.path, ocr_image)
        self.assertEqual(warning, "")
        self.assertIn("星辰广告", pages[0][1])


if __name__ == "__main__":
    unittest.main()
