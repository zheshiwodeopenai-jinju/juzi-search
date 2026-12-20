"""All drawings are generated in temporary folders. No customer files are needed."""

import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import cdr_reader as cdr


def _make_cdr_samples(folder, extra_shapes=""):
    svg = folder / "poster.svg"
    svg.write_text(
        '<svg width="480" height="180" xmlns="http://www.w3.org/2000/svg">'
        + extra_shapes +
        '<text x="30" y="95" fill="#000000" font-family="Microsoft YaHei" '
        'font-size="42">青禾咖啡店</text></svg>', encoding="utf-8")
    commands = [("open", {"path": str(svg)})]
    for v in (12, 14, 17):
        commands.append(("save", {"path": str(folder / f"海报{v}.cdr"), "version": v}))
    commands += [
        ("run_commands", {"commands": [{"cmd": "outline_all_text"}]}),
        ("save", {"path": str(folder / "转曲.cdr"), "version": 17}),
    ]
    data = "".join(json.dumps(dict(id=i, jsonrpc="2.0", method="tools/call",
                                   params=dict(name=tool, arguments=args))) + "\n"
                   for i, (tool, args) in enumerate(commands, 1))
    run = subprocess.run(
        [cdr.find_vdr(), "--mcp"], input=data.encode(), capture_output=True, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=60,
        env=dict(os.environ, TRACEDRAW_CONFIG_DIR=str(folder), TRACEDRAW_WRITE_ROOTS=str(folder)))
    for reply in run.stdout.splitlines():
        if json.loads(reply)["result"]["isError"]:
            raise AssertionError(reply)


class CdrReaderTests(unittest.TestCase):
    def test_vdr_only_uses_configured_absolute_path(self):
        with patch.dict(os.environ, {"VDR_EXE": ""}):
            self.assertIsNone(cdr.find_vdr())
            os.environ["VDR_EXE"] = "cdr_reader.py"
            self.assertIsNone(cdr.find_vdr())
            local = self.root / "图形程序.exe"
            local.touch()
            os.environ["VDR_EXE"] = f'"{local}"'
            self.assertEqual(cdr.find_vdr(), str(local))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(cdr.close_vdr)
        self.root = Path(folder.name)

    def test_native_group_clip_and_table_text(self):
        reader = Mock()
        reader.call.return_value = {"object": {"kind": {
            "type": "clipframe", "frame": {"kind": {"type": "rect"}},
            "contents": [{"kind": {"type": "table", "cells": [
                {"text": [{"text": "海"}, {"text": "报"}]}]}}]}}}
        page = {"layers": [{"objects": [{"type": "group", "children": [
            {"type": "text", "text": "图层内容"}, {"type": "clip_frame", "id": 7}]}]}]}
        self.assertEqual(cdr._read_page(reader, page), ("图层内容\n海报", False))
        reader.call.assert_called_once_with("object_state", id=7)

    @patch.object(cdr, "find_vdr", return_value=None)
    def test_preview_fallback_never_relabels_cover_as_page_two(self, _):
        path = self.root / "包装.cdr"
        image = BytesIO()
        Image.new("RGB", (280, 200), "blue").save(image, "PNG")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("content/data/page1.dat", b"X" * 2000)
            archive.writestr("previews/page1.png", image.getvalue())
        pages, warning = cdr.read_cdr(str(path), lambda _: "预览文字")
        self.assertEqual(pages, [(1, "预览文字")])
        self.assertIn("预览", warning)
        self.assertTrue(cdr.render_cdr(str(path)).startswith(b"\x89PNG"))
        self.assertEqual(cdr.render_cdr(str(path), 2), b"")

    @patch.object(cdr, "find_vdr", return_value=None)
    def test_preview_stream_without_vdr_handles_missing_page_numbers(self, _):
        path = self.root / "包装.cdr"
        image = BytesIO()
        Image.new("RGB", (800, 400), "blue").save(image, "PNG")
        with zipfile.ZipFile(path, "w") as archive:
            for name in ("page03", "page1", "thumbnail"):
                archive.writestr(f"previews/{name}.png", image.getvalue())
        images = {}
        pages, warning = cdr.read_cdr(str(path), image_sink=images.__setitem__)
        self.assertEqual(pages, [])
        self.assertIn("预览", warning)
        self.assertEqual(list(images), [1, 3])
        with Image.open(BytesIO(images[3])) as img:
            self.assertEqual(max(img.size), 720)

    def test_failed_image_index_does_not_lose_native_text_or_ocr(self):
        doc = {"pages": [{"layers": [{"objects": items}]} for items in (
            [{"type": "text", "text": "封面"}], [], [{"type": "bitmap"}])]}
        reader = Mock()
        reader.png.side_effect = [b"native", b"scan"]
        sink = Mock(side_effect=[RuntimeError(), None])
        ocr = Mock(return_value="海报")
        with patch.object(cdr, "_document", return_value=nullcontext((reader, doc))):
            pages, warning = cdr.read_cdr("sample.cdr", ocr, image_sink=sink)
        self.assertEqual(pages, [(1, "封面"), (3, "海报")])
        self.assertIn("第 1 页", warning)
        self.assertEqual([call.args[1:] for call in reader.png.call_args_list], [(1, 720), (3, 1920)])
        self.assertIs(sink.call_args.args[1], ocr.call_args.args[0])

    def test_failed_render_keeps_text_and_later_page_images(self):
        doc = {"pages": [{"layers": [{"objects": [{"type": "text", "text": word}]}]}
                         for word in ("封面", "背面")]}
        reader = Mock()
        reader.png.side_effect = [RuntimeError(), b"back"]
        sink = Mock()
        with patch.object(cdr, "_document", return_value=nullcontext((reader, doc))):
            pages, warning = cdr.read_cdr(str(self.root / "sample.cdr"), image_sink=sink)
        self.assertEqual(pages, [(1, "封面"), (2, "背面")])
        self.assertIn("第 1 页", warning)
        sink.assert_called_once_with(2, b"back")

    def test_full_page_batch_handles_groups_hidden_layers_and_page_numbers(self):
        shape = {"id": 12, "type": "group",
                 "bounds_mm": {"x0": -400, "y0": -200, "x1": 1000, "y1": 800},
                 "children": [{"type": "text", "id": 14, "text": "边缘字样"}]}
        hidden = {"id": 13, "type": "curve",
                  "bounds_mm": {"x0": -500000, "y0": 0, "x1": 0, "y1": 100}}
        pages = [{"id": 7, "size_mm": {"width": 100, "height": 50},
                  "layers": [{"objects": [shape]}, {"visible": False, "objects": [hidden]}]},
                 {"id": 8, "layers": []},
                 {"id": 9, "size_mm": {"width": 100, "height": 50},
                  "layers": [{"objects": [dict(hidden, id=17)]}]}]
        doc = dict(revision=0, document_token="test", pages=pages, import_warnings=["missing artwork"])
        reader = Mock()
        reader.png.side_effect = [b"first", b"third"]
        images = {}
        with patch.object(cdr, "_document", return_value=nullcontext((reader, doc))):
            text, warning = cdr.read_cdr("sample.cdr", full_sink=images.__setitem__)
        self.assertEqual(text, [(1, "边缘字样")])
        self.assertIn("VDR", warning)
        self.assertEqual(images, {1: b"first", 3: b"third"})
        reader.call.assert_called_once()
        commands = reader.call.call_args.kwargs["commands"]
        self.assertEqual([c["page"] for c in commands if c["cmd"] == "resize_page"], [7, 9])
        self.assertEqual([c["shapes"] for c in commands if c["cmd"] == "transform_shapes"], [[12], [17]])
        self.assertLess(commands[0]["size"]["width"], 1500)
        self.assertLess(commands[2]["size"]["width"], 11000)

    @patch.object(cdr, "find_vdr", return_value=None)
    def test_embedded_thumbnail_is_never_reported_as_a_full_render(self, _):
        path = self.root / "旧封面.cdr"
        image = BytesIO()
        Image.new("RGB", (100, 100), "red").save(image, "PNG")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("previews/page1.png", image.getvalue())
        full, small = Mock(), Mock()
        self.assertTrue(cdr.read_cdr(str(path), full_sink=full, image_sink=small)[1])
        full.assert_not_called()
        small.assert_called_once()

    @unittest.skipUnless(cdr.find_vdr(), "未安装本机 VDR")
    def test_real_off_sheet_artwork_survives_full_render_and_preview(self):
        # Two opposite corners are completely outside the original 480x180 sheet.
        _make_cdr_samples(self.root,
                          '<rect x="-500" y="350" width="400" height="200" fill="#ff0000"/>'
                          '<rect x="800" y="-250" width="400" height="200" fill="#00ff00"/>')
        path = self.root / "海报17.cdr"
        before = path.read_bytes(), path.stat().st_mtime_ns
        images = {}
        result = cdr.read_cdr(str(path), full_sink=images.__setitem__)
        self.assertEqual(result, ([(1, "青禾咖啡店")], ""))
        for png in (images[1], cdr.render_cdr(str(path))):
            with Image.open(BytesIO(png)) as img:
                self.assertTrue(2199 <= max(img.size) <= 3200)
                self.assertEqual(img.getpixel((img.width // 10, 9 * img.height // 10))[:3], (255, 0, 0))
                self.assertEqual(img.getpixel((9 * img.width // 10, img.height // 10))[:3], (0, 255, 0))
        self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))

    def test_broken_file_is_reported(self):
        path = self.root / "损坏文件.cdr"
        path.write_bytes(b"RIFF")
        pages, warning = cdr.read_cdr(str(path))
        self.assertFalse(pages)
        self.assertTrue(warning)

    @unittest.skipUnless(cdr.find_vdr(), "未安装本机 VDR")
    def test_native_cdr_versions_and_outline(self):
        _make_cdr_samples(self.root)
        callback = Mock(return_value="转曲示例")
        for version in (12, 14, 17):
            path = self.root / f"海报{version}.cdr"
            before = path.read_bytes()
            images = {}
            result = cdr.read_cdr(str(path), callback, image_sink=images.__setitem__)
            self.assertEqual(result, ([(1, "青禾咖啡店")], ""))
            with Image.open(BytesIO(images[1])) as img:
                self.assertAlmostEqual(max(img.size), 720, delta=1)
            self.assertTrue(cdr.render_cdr(str(path)).startswith(b"\x89PNG"))
            self.assertEqual(before, path.read_bytes())
        callback.assert_not_called()
        outline = str(self.root / "转曲.cdr")
        self.assertIn("OCR", cdr.read_cdr(outline)[1])
        self.assertEqual(cdr.read_cdr(outline, callback), ([(1, "转曲示例")], ""))
        with Image.open(BytesIO(callback.call_args.args[0])) as img:
            self.assertLessEqual(max(img.size), 1921)
        process = cdr._session.process
        cdr.close_vdr()
        self.assertIsNotNone(process.poll())


if __name__ == "__main__":
    unittest.main()
