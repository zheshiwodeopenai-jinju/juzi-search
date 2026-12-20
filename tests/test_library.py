"""End-to-end scan and search tests using an isolated catalogue and fake parsers."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import library
import worker


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.folder = self.home / "客户资料"
        self.folder.mkdir()
        self.path = self.home / "index.sqlite"
        self.db = library.initialize(self.path)
        self.addCleanup(self.db.close)
        self.rid = library.add_root(self.db, self.folder)
        self.stop = threading.Event()
        self.report = Mock()
        # Exercise the actual worker and its independent SQLite connection.
        # Only replace the native parser process. A form feed starts another page.
        proc = patch.object(worker.Parser, "call", side_effect=self.read)
        self.extract = proc.start()
        self.addCleanup(proc.stop)

    @staticmethod
    def read(path):
        return list(enumerate(Path(path).read_text(encoding="utf-8").split("\f"), 1)), ""

    def make(self, name, text):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def scan(self):
        worker.scan(self.path, self.stop, self.report)

    def test_new_formats_use_same_incremental_scan_and_filters(self):
        art = self.make("新客户/海报.Ai", "开业庆典")
        self.make("新客户/海报.PsD", "开业庆典")
        self.make("新客户/海报.psd.tmp", "未保存")
        self.scan()
        self.assertEqual(self.extract.call_count, 2)
        for kind in ("AI", "PSD"):
            self.assertEqual(library.counts(self.db)[kind.lower()], 1)
            hits, total = library.search(self.db, "开业", kind=kind, grouped=True)
            self.assertEqual(total, 1)
            self.assertEqual(hits[0].data["kind"], kind)
        self.scan()
        self.assertEqual(self.extract.call_count, 2)
        art.write_text("节日活动修订版", encoding="utf-8")
        self.make("新客户/补充.ai", "节日活动")
        self.scan()
        self.assertEqual(self.extract.call_count, 4)
        self.assertEqual(library.search(self.db, "节日", kind="AI", content_only=True)[1], 2)
        self.assertEqual(library.search(self.db, "开业", kind="AI")[1], 0)

    def test_chinese_paths_pages_and_compound_terms(self):
        self.make("云岭门店/招牌.CDR", "封面\f星\u200b辰\n广　告　ＡＢＣ１２３")
        self.make("不同客户/画册.pdf", "星辰广告")
        self.make("云岭门店/说明.txt", "星辰广告")
        self.make("云岭门店/~$临时.pdf", "星辰广告")
        self.scan()
        self.assertEqual(self.extract.call_count, 2)
        hits, total = library.search(self.db, "星辰广告", content_only=True)
        self.assertEqual(total, 2)
        self.assertEqual({h.data["kind"] for h in hits}, {"PDF", "CDR"})
        hits, total = library.search(self.db, "云岭门店 星辰广告 abc123")
        self.assertEqual(total, 1)
        self.assertEqual(hits[0].data["name"], "招牌.CDR")
        self.assertEqual(hits[0].page, 2)
        self.assertIn("星辰广告", library.norm(hits[0].snippet))
        self.assertEqual(library.search(self.db, "云岭门店")[0][0].source, "目录")
        self.assertEqual(library.search(self.db, "招牌")[0][0].source, "文件名")
        self.assertEqual(library.search(self.db, "云岭门店 星辰", content_only=True)[1], 0)
        self.assertEqual(library.search(self.db, "星辰广告", kind="PDF")[1], 1)
        self.assertEqual(library.search(self.db, "星辰 未出现的词")[1], 0)
        self.assertEqual(library.search(self.db, "%_")[1], 0)

    def test_grouped_results_count_matching_files_and_page_by_folder(self):
        for file in ("甲/01.pdf", "甲/02.cdr", "乙/03.cdr", "丙/04.pdf"):
            self.make(file, "开业海报")
        self.make("甲/00.pdf", "菜单")
        self.scan()
        opts = dict(query="开业", sort=2, grouped=True, limit=2)
        first, total = library.search(self.db, **opts)
        self.assertEqual(total, 3)
        self.assertEqual([(h.data["name"], h.matches) for h in first],
                         [("01.pdf", 2), ("03.cdr", 1)])
        last, total = library.search(self.db, **opts, offset=2)
        self.assertEqual(total, 3)
        self.assertEqual([h.data["name"] for h in last], ["04.pdf"])
        hits, total = library.search(self.db, "开业", sort=2, limit=2, offset=2)
        self.assertEqual(total, 4)
        self.assertEqual([h.data["name"] for h in hits], ["03.cdr", "04.pdf"])

    def test_matched_page_even_for_a_customer_named_folder(self):
        self.make("星辰/传单.pdf", "封面\f星辰广告\f星辰广告 开业促销")
        self.scan()
        self.assertEqual(library.search(self.db, "星辰")[0][0].page, 2)
        self.assertEqual(library.search(self.db, "星辰 开业")[0][0].page, 3)
        self.assertEqual(library.search(self.db, "传单")[0][0].source, "文件名")

    def test_unchanged_files_are_reused_and_missing_files_are_pruned(self):
        self.make("01.cdr", "初版")
        removed = self.make("02.pdf", "保留")
        self.scan()
        self.extract.reset_mock()
        self.scan()
        self.extract.assert_not_called()
        changed = self.make("01.cdr", "修改后的版本")
        self.scan()
        self.extract.assert_called_once_with(str(changed))
        self.assertEqual(library.search(self.db, "初版")[1], 0)
        self.assertEqual(library.search(self.db, "修改后")[1], 1)
        removed.unlink()
        self.scan()
        self.assertEqual(library.counts(self.db)["total"], 1)
        self.assertEqual(library.search(self.db, "保留")[1], 0)

    def test_change_during_extraction_discards_stale_text(self):
        self.make("海报.pdf", "旧设计")

        def delayed_reader(path):
            result = self.read(path)
            self.make("海报.pdf", "刚保存的新设计")
            return result

        self.extract.side_effect = delayed_reader
        self.scan()
        self.assertEqual(library.counts(self.db)["pending"], 1)
        self.assertEqual(library.search(self.db, "旧设计")[1], 0)
        self.extract.side_effect = self.read
        self.scan()
        self.assertEqual(library.search(self.db, "新设计")[1], 1)

    def test_cancel_in_flight_resumes_pending_document(self):
        self.make("价目表.cdr", "新品上市")

        def cancel(path):
            self.stop.set()
            return self.read(path)

        self.extract.side_effect = cancel
        self.scan()
        self.assertEqual(library.counts(self.db)["pending"], 1)
        self.assertEqual(library.search(self.db, "新品")[1], 0)
        self.stop.clear()
        self.extract.side_effect = self.read
        self.scan()
        self.assertEqual(library.search(self.db, "新品")[1], 1)
        self.assertEqual(library.counts(self.db)["pending"], 0)

    def test_incomplete_traversals_keep_previous_records(self):
        self.make("客户/展板.pdf", "会展中心")
        self.scan()
        self.extract.reset_mock()

        def cancelled(*args, **kwargs):
            self.stop.set()
            return iter(())

        with patch("library.os.walk", side_effect=cancelled):
            self.scan()
        self.stop.clear()
        self.assertEqual(library.search(self.db, "会展")[1], 1)

        def offline(base, onerror):
            onerror(FileNotFoundError("网络共享离线"))
            return iter(())

        # Also simulate an accessible parent with an inaccessible subfolder.
        for parent_visible in (False, True):
            with patch("library.os.walk", side_effect=offline), \
                    patch("library.os.path.isdir", return_value=parent_visible):
                self.scan()
            self.assertEqual(library.search(self.db, "会展")[1], 1)
            self.assertIn("离线", self.db.execute("SELECT error FROM roots").fetchone()[0])
        self.scan()
        self.extract.assert_not_called()
        self.assertEqual(self.db.execute("SELECT error FROM roots").fetchone()[0], "")

    def test_warning_retry_and_forget_leave_source_files_alone(self):
        path = self.make("门头/效果图.cdr", "印刷定稿")
        before = path.read_bytes(), path.stat().st_mtime_ns
        self.extract.side_effect = None
        self.extract.return_value = ([], "无法识别")
        self.scan()
        self.assertEqual(library.search(self.db, "门头", kind="warn")[1], 1)
        library.retry(self.db)
        self.extract.side_effect = self.read
        self.scan()
        self.assertEqual(library.search(self.db, "印刷定稿", root_id=self.rid)[1], 1)
        self.assertEqual(library.counts(self.db)["warn"], 0)
        for duplicate in (self.folder, self.folder / "门头", self.home):
            with self.assertRaises(ValueError):
                library.add_root(self.db, duplicate)
        library.forget(self.db, self.rid)
        self.assertEqual(library.counts(self.db)["total"], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM contents").fetchone()[0], 0)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)


if __name__ == "__main__":
    unittest.main()
