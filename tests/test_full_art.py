"""Integration boundaries for large drawings, separate sheets and incomplete documents."""
import os
import tempfile
import unittest
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from io import BytesIO
from PIL import Image

import cdr_reader
import full_art
import worker


class CanvasTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "测试.cdr"
        self.file.write_bytes(b"PK\x03\x04truncated")
        buf = BytesIO()
        Image.new("RGB", (100, 66), "red").save(buf, "PNG")
        self.img = buf.getvalue()

    def test_page_turns_reuse_document_and_reload_after_edit(self):
        self.file.write_bytes(b"RIFF test")
        reader = Mock()
        reader.png.return_value = self.img
        session = full_art.PreviewSession()
        self.addCleanup(session.close)
        doc = {"pages":[{"layers":[]},{"layers":[]}]}
        with patch("cdr_reader.find_vdr", return_value="fake-vdr"), \
             patch("cdr_reader._document", side_effect=lambda path:nullcontext((reader,doc))) as opened:
            path = str(self.file)
            self.assertEqual(session.get(path,1), self.img)
            self.assertEqual(session.get(path,2), self.img)
            self.assertEqual(opened.call_count, 1)
            self.file.write_bytes(b"changed")
            self.assertEqual(session.get(path,1), self.img)
            self.assertEqual(opened.call_count, 2)

    def test_timeout_accounts_for_page_count(self):
        with zipfile.ZipFile(self.file, "w") as z:
            for n in range(51):
                z.writestr(f"content/data/page{n+1}.dat", b"draw")
        self.assertGreater(worker._time_limit(str(self.file),0), 1800)
        self.assertLess(worker._time_limit(str(self.file),1), 360)

    @patch("pdf_reader.ocr_image", return_value="图片正文")
    @patch("cdr_reader.find_vdr", return_value=None)
    def test_corel_only_indexes_and_previews_requested_page(self, *_):
        self.file.write_bytes(b"RIFF fake drawing")
        path = str(self.file)
        def corel(path, sink, target=0):
            sink(target or 2, self.img)
            return [(2,"中文图层")], ""
        with patch("corel_reader.read_corel", side_effect=corel) as read, \
             patch("cdr_reader._document") as vdr:
            pages, note, features, meta = worker._extract(path)
            self.assertFalse(note)
            self.assertEqual(meta["source"], "CorelDRAW")
            self.assertIn("中文图层", pages[0][1])
            self.assertIn("图片正文", pages[0][1])
            self.assertEqual(features[0][0], 2)
            self.assertEqual(worker._preview(path, 2), self.img)
            self.assertEqual(read.call_args.kwargs["target"], 2)
            vdr.assert_not_called()

    def test_legacy_ai_import_and_reject_placeholder(self):
        path = self.file.with_suffix(".ai")
        path.write_bytes(b"%!PS-Adobe-3.0\n(Poster) Tx\n%%EOF")
        def corel(path, sink, target):
            sink(1, self.img)
            return [(1, "Poster")], ""
        with patch("corel_reader.read_corel", side_effect=corel), \
             patch("pdf_reader.ocr_image", return_value=""):
            self.assertEqual(worker._preview(str(path), 1), self.img)
            self.assertEqual(worker._extract(str(path))[3]["source"], "CorelDRAW")
        def placeholder(path, sink, target):
            sink(1, self.img)
            return [(1, "Illustrator without PDF content")], ""
        with patch("corel_reader.read_corel", side_effect=placeholder):
            self.assertFalse(worker._preview(str(path), 1))
            self.assertEqual(worker._extract(str(path))[0], [(1, "Poster")])

    def test_warning_type_distinguishes_fonts_from_object_loss(self):
        font = "embedded member holds no font that can be read"
        size = "no readable page size; assuming A4"
        for messages,expected in (([font],cdr_reader.FONT_NOTE),([size],cdr_reader.SHEET_NOTE),
                                  ([font,"object not modelled"],cdr_reader.OBJECT_NOTE)):
            self.assertEqual(cdr_reader.warning_type(dict(import_warnings=messages)),expected)

    def test_embedded_images_never_claim_layout_or_page_recovery(self):
        import sys
        embedded = Mock()
        embedded.read_embedded.side_effect = lambda path,sink,**kwargs: sink(5,self.img)
        with patch.dict(sys.modules, {"cdr_embedded":embedded}), \
             patch("cdr_reader.read_cdr",return_value=([],"未读到画面")), \
             patch("pdf_reader.ocr_image",return_value="图片文字"):
            text,note,features,info = full_art.extract(str(self.file))
        self.assertEqual(info["source"],"embedded")
        self.assertEqual(info["parts"],[])
        self.assertIn("无法恢复排版", note)
        self.assertEqual(text, [(5,"图片文字")])
        self.assertEqual(features[0][0],5)

    def test_absent_vdr_cannot_index_a_zip_thumbnail_as_full_canvas(self):
        with zipfile.ZipFile(self.file, "w") as z:
            z.writestr("previews/thumbnail.png", self.img)
        with patch("cdr_reader.find_vdr", return_value=None):
            text,note,features,info = full_art.extract(str(self.file))
        self.assertFalse(features)
        self.assertFalse(text)
        self.assertIn("未获得完整画布", note)
        self.assertEqual(info["source"],"failed")
