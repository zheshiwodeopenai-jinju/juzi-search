"""Synthetic catalogue only. All application launches are mocked."""

import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from PIL import Image

import library
import mcp_tools
from visual import feature


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.launch = self.enterContext(patch("mcp_tools._launch"))
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.index = self.base / "中文 #索引.db"
        self.db = library.initialize(self.index)
        self.addCleanup(self.db.close)
        self.tools = mcp_tools.SearchTools(self.index)
        self.addCleanup(self.tools.close)
        self.pic = self.base / "样本.png"
        Image.new("RGB", (64, 64), "blue").save(self.pic)
        red = feature(self.pic.read_bytes())
        Image.new("RGB", (64, 64), "red").save(self.pic)
        match = feature(self.pic.read_bytes())
        self.encoded = base64.b64encode(self.pic.read_bytes()).decode("ascii")
        for customer, filename in [("甲", "横幅.cdr"), ("乙", "包装.psd"), ("丙", "")]:
            folder = self.base / customer
            folder.mkdir()
            library.save_customer(self.db, customer, [str(folder)])
            if filename:
                (folder / filename).write_bytes(b"synthetic")
        for root in self.db.execute("SELECT * FROM roots").fetchall():
            library.discover(self.db, root, Event(), lambda *args: None)
        for row in self.db.execute("SELECT * FROM files").fetchall():
            parts = [(3, 2, [0, 0, 1, 1], match, "开业大吉")] if row["kind"] == "CDR" else []
            library.save_pages(self.db, row, [(1, "封面"), (3, "开业大吉")], "",
                               [(1, red)], {"source": row["kind"], "parts": parts})

    def call(self, name, **args):
        result = self.tools.call(name, args)
        json.dumps(result, allow_nan=False)
        return result

    def test_names_and_customer_counts_only(self):
        specs = mcp_tools.tool_specs()
        self.assertEqual({s["name"] for s in specs},
                         {"list_customers", "search_files", "search_image", "open_file"})
        json.dumps(specs)
        image = next(s for s in specs if s["name"] == "search_image")
        self.assertNotIn("oneOf", image["inputSchema"])
        self.assertIn("二选一", image["description"])
        rows = self.call("list_customers")["customers"]
        self.assertEqual({r["name"]: r["count"] for r in rows}, {"甲": 1, "乙": 1, "丙": 0})
        self.assertTrue(all(set(r) == {"name", "count"} for r in rows))

    def test_unc_design_paths_and_reserved_names(self):
        self.assertTrue(mcp_tools._safe_path(Path(r"\\fileserver\设计文件\客户\文件.ai")))
        for value in (r"C:\design\NUL.ai", r"C:\design\a.ai:stream", r"\\?\C:\a.ai",
                      r"C:\design\..\a.ai", "file:///D:/design/a.ai"):
            self.assertFalse(mcp_tools._safe_path(Path(value)))

    def test_normalized_compound_terms_and_filters(self):
        results = self.call("search_files", query="开业 横幅", kind="CDR", customer="甲")
        self.assertEqual(results["total"], 1)
        first = results["results"][0]
        self.assertEqual((first["page"], first["part"]), (3, 2))
        self.assertIn("开业", first["snippet"])
        self.assertIsNone(first["score"])
        self.assertEqual(self.call("search_files", query="横幅", content_only=True)["total"], 0)
        self.assertEqual(self.call("search_files", query="开业", customer="没有")["total"], 0)
        limited = self.call("search_files", query="开业", limit=1)
        self.assertEqual((limited["total"], len(limited["results"])), (2, 1))

    def test_image_inputs_rank_parts_and_filter_without_writing(self):
        version = self.db.execute("PRAGMA data_version").fetchone()[0]
        for image in ({"image_path": str(self.pic)}, {"image_base64": self.encoded},
                      {"image_base64": "data:image/png;base64," + self.encoded}):
            rows = self.call("search_image", **image)["results"]
            self.assertEqual([r["kind"] for r in rows], ["CDR", "PSD"])
            self.assertGreater(rows[0]["score"], rows[1]["score"])
            self.assertEqual(rows[0]["score"], 100.0)
            self.assertEqual((rows[0]["page"], rows[0]["part"], rows[0]["snippet"]), (3, 2, "开业大吉"))
            self.assertEqual(self.call("search_image", **image, query="包装", customer="乙",
                                       kind="PSD")["total"], 1)
            self.assertEqual(self.call("search_image", **image, query="不存在")["total"], 0)
        self.assertEqual(version, self.db.execute("PRAGMA data_version").fetchone()[0])
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='ranked'").fetchone())

    def test_invalid_and_oversize_images(self):
        for args in ({}, {"image_base64": "broken"}, {"image_base64": "Zm9v"},
                     {"image_path": str(self.pic), "image_base64": self.encoded},
                     {"image_path": "https://invalid.test/example.png"},
                     {"image_path": r"\\example\share\image.jpg"},
                     {"image_path": r"\\.\pipe\test.png"},
                     {"image_path": "relative.png"}, {"image_path": str(self.index)}):
            with self.subTest(args=list(args)), self.assertRaises(ValueError):
                self.call("search_image", **args)
        with patch.object(mcp_tools, "MAX_PIXELS", 20), self.assertRaises(ValueError):
            self.call("search_image", image_path=str(self.pic))
        with patch.object(mcp_tools, "MAX_BYTES", 32), self.assertRaises(ValueError):
            self.call("search_image", image_base64=self.encoded)

    def test_invalid_arguments(self):
        for args in ({}, {"query": " "}, {"query": "开业", "kind": "EXE"},
                     {"query": "开业", "limit": False}, {"query": "开业", "limit": 100},
                     {"query": "开业", "content_only": "yes"}, {"query": 2}, {"query": "开业", "path": "."}):
            with self.assertRaises(ValueError):
                self.call("search_files", **args)
        with self.assertRaises(ValueError):
            self.call("execute")
        with self.assertRaises(ValueError):
            self.call("list_customers", path=".")
        self.launch.assert_not_called()

    def test_open_only_returned_files_in_session(self):
        row = self.call("search_files", query="横幅")["results"][0]
        token = row["file_ref"]
        self.assertTrue(self.call("open_file", file_ref=token)["opened"])
        self.launch.assert_called_once_with(Path(row["path"]), "file")
        self.call("open_file", file_ref=token, mode="folder")
        self.launch.assert_called_with(Path(row["path"]), "folder")
        self.launch.reset_mock()
        for args in ({"file_ref": row["path"]}, {"file_ref": str(row["id"])},
                     {"file_ref": token, "path": row["path"]}, {"file_ref": token, "mode": "cmd"}):
            with self.assertRaises(ValueError):
                self.call("open_file", **args)
        with self.assertRaises(ValueError):
            mcp_tools.SearchTools(self.index).call("open_file", {"file_ref": token})
        self.tools.close()
        with self.assertRaises(ValueError):
            self.call("open_file", file_ref=token)
        self.launch.assert_not_called()

    def test_stale_index_and_untrusted_path(self):
        row = self.call("search_files", query="横幅")["results"][0]
        Path(row["path"]).write_bytes(b"replaced document")
        with self.assertRaises(ValueError):
            self.call("open_file", file_ref=row["file_ref"])
        outside = self.base / "outside.cdr"
        outside.write_bytes(b"synthetic")
        with self.db:
            self.db.execute("UPDATE files SET path=?,modified=? WHERE id=?",
                            (str(outside), outside.stat().st_mtime_ns, row["id"]))
        with self.assertRaises(ValueError):
            self.call("open_file", file_ref=row["file_ref"])
        fresh = self.call("search_files", query="横幅")["results"][0]
        with self.assertRaises(ValueError):
            self.call("open_file", file_ref=fresh["file_ref"])
        self.launch.assert_not_called()

    def test_missing_index_never_created(self):
        path = self.base / "not-there.db"
        with self.assertRaises(ValueError):
            mcp_tools.SearchTools(path).call("list_customers", {})
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
