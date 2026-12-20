"""Customer folders and incremental scans against a disposable, on-disk catalogue."""

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

import library
import worker
from visual import feature


def artwork(color):
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=220, height=120)
        page.draw_rect(page.rect, fill=color)
        page.draw_circle((70, 60), 38, fill=(1, 1, 1))
        return page.get_pixmap().tobytes("png")


class CustomerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.target = artwork((0.15, 0.72, 0.42))
        cls.green = feature(cls.target)
        cls.red = feature(artwork((0.9, 0.1, 0.3)))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.index = self.home / "customers.sqlite"
        self.db = library.initialize(self.index)
        self.addCleanup(self.db.close)
        self.a, self.b, self.c, self.d = [self.home / s for s in ("门店", "网店", "门店二", "海报")]
        for folder in (self.a, self.b, self.c, self.d):
            folder.mkdir()
        # Only replace the native parser. Keep discovery, visual ranking and SQL real.
        mock = patch.object(worker.Parser, "call", side_effect=self.extract)
        self.parser = mock.start()
        self.addCleanup(mock.stop)

    def extract(self, path):
        pages = list(enumerate(Path(path).read_text(encoding="utf-8").split("\f"), 1))
        images = [(n, self.green if "绿色" in body else self.red) for n, body in pages]
        return pages, "", images

    def write(self, folder, name, text):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def save(self, name, *folders, customer_id=None):
        return library.save_customer(self.db, name, list(map(str, folders)), customer_id=customer_id)

    def roots(self, customer_id):
        return {Path(row["path"]): row["id"] for row in self.db.execute(
            "SELECT id, path FROM roots WHERE customer_id=?", (customer_id,))}

    def scan(self, ids=None):
        worker.scan(self.index, threading.Event(), lambda *_: None, root_ids=ids)

    def snapshot(self):
        # Include both text and artwork to detect premature deletes during failed edits.
        return {table: set(map(tuple, self.db.execute(f"SELECT * FROM {table}")))
                for table in ("customers", "roots", "files", "contents", "visuals")}

    def test_customer_scope_precedes_grouping_paging_and_image_ranking(self):
        first = self.save("甲公司", self.a, self.b)
        second = self.save("乙公司", self.c)
        self.write(self.a, "印刷/价目表.pdf", "封面\f绿色特价")
        self.write(self.a, "印刷/招牌.cdr", "特价")
        self.write(self.b, "广告.pdf", "特价")
        self.write(self.c, "印刷/价目表.pdf", "绿色特价")
        self.scan()
        self.assertEqual(library.counts(self.db)["total"], 4)
        stat = library.counts(self.db, customer_id=first)
        self.assertEqual((stat["total"], stat["pdf"], stat["cdr"]), (3, 2, 1))
        self.assertEqual(library.counts(self.db, customer_id=second)["total"], 1)
        self.assertEqual(library.search(self.db, "甲公司 特价")[1], 3)
        self.assertEqual(library.search(self.db, "甲公司", content_only=True)[1], 0)
        options = dict(customer_id=first, content_only=True)
        hits, total = library.search(self.db, "绿色特价", **options)
        self.assertEqual((total, hits[0].page), (1, 2))
        self.assertEqual(hits[0].data["customer_name"], "甲公司")
        self.assertEqual(hits[0].data["root"], self.roots(first)[self.a])
        self.assertEqual(library.search(self.db, "特价", kind="CDR", **options)[1], 1)
        self.assertEqual(library.search(self.db, "特价", **options, limit=1, offset=1)[1], 3)
        library.VisualRanking().update(self.db, self.target, lambda: False)
        hits, total = library.search(self.db, "特价", visual=True, grouped=True, **options)
        self.assertEqual(total, 2)
        self.assertEqual((hits[0].matches, hits[0].page, hits[0].score), (2, 2, 100))
        hits, total = library.search(self.db, visual=True, customer_id=second)
        self.assertEqual((total, hits[0].page, hits[0].score), (1, 1, 100))
        self.assertEqual(hits[0].data["root"], self.roots(second)[self.c])

    def test_edit_reuses_unchanged_folder_and_scans_only_requested_roots(self):
        customer = self.save("门店客户", self.a, self.b)
        other = self.save("另一客户", self.c)
        self.write(self.a, "主稿.pdf", "绿色主稿")
        removed = self.write(self.b, "旧稿.cdr", "停用")
        self.write(self.c, "封面.pdf", "初稿")
        self.scan()
        old = self.roots(customer)
        self.parser.reset_mock()
        self.write(self.c, "封面.pdf", "更新后的封面")
        new = self.write(self.d, "展架.cdr", "新展架")
        result = self.save("改名客户", self.d, self.a, customer_id=customer)
        self.assertEqual(result, customer)
        current = self.roots(customer)
        self.assertEqual(set(current), {self.a, self.d})
        self.assertEqual(current[self.a], old[self.a])
        self.assertTrue(removed.is_file())
        self.assertEqual(library.search(self.db, "停用")[1], 0)
        self.assertEqual(library.search(self.db, "绿色主稿", customer_id=customer)[1], 1)
        self.assertEqual(library.search(self.db, "改名客户 绿色主稿")[1], 1)
        self.assertEqual(library.search(self.db, "门店客户")[1], 0)
        self.scan([current[self.d]])
        self.parser.assert_called_once_with(str(new))
        self.assertEqual(library.search(self.db, "新展架", customer_id=customer)[1], 1)
        self.assertEqual(library.search(self.db, "初稿", customer_id=other)[1], 1)
        self.assertEqual(library.counts(self.db)["total"], 3)
        self.parser.reset_mock()
        self.scan()
        self.parser.assert_called_once_with(str(self.c / "封面.pdf"))
        self.assertEqual(library.search(self.db, "更新", customer_id=other)[1], 1)
        self.assertEqual(self.db.execute("SELECT name FROM customers WHERE id=?", (customer,)).fetchone()[0],
                         "改名客户")

    def test_offline_root_survives_edits_and_recovers_incrementally(self):
        customer = self.save("离线客户", self.a)
        self.write(self.a, "展板.cdr", "绿色展板")
        self.scan()
        rid = self.roots(customer)[self.a]
        self.parser.reset_mock()
        offline = self.home / "模拟离线"
        self.a.rename(offline)
        self.scan([rid])
        self.assertTrue(self.db.execute("SELECT error FROM roots WHERE id=?", (rid,)).fetchone()[0])
        self.save("更新名称", self.a, self.b, customer_id=customer)
        self.assertEqual(self.roots(customer)[self.a], rid)
        self.assertEqual(library.search(self.db, "绿色展板", customer_id=customer)[1], 1)
        library.VisualRanking().update(self.db, self.target, lambda: False)
        self.assertEqual(library.search(self.db, customer_id=customer, visual=True)[0][0].score, 100)
        offline.rename(self.a)
        self.scan([rid])
        self.parser.assert_not_called()
        self.assertFalse(self.db.execute("SELECT error FROM roots WHERE id=?", (rid,)).fetchone()[0])

    def test_invalid_edits_are_atomic_within_and_across_customers(self):
        first = self.save("甲公司", self.a)
        self.save("乙公司", self.b)
        self.write(self.a, "子目录/主稿.pdf", "绿色特价")
        self.write(self.b, "子目录/店招.cdr", "定稿")
        self.scan()
        before = self.snapshot()
        for name, folders, customer in [
            ("　 ", [self.c], None),
            ("没有目录", [], None),
            ("甲公司", [self.c], None),
            ("甲 公　司", [self.c], None),
            ("乙公司", [self.c], first),
            ("新客户", [self.c, self.c], None),
            ("新客户", [self.c, self.a], None),
            ("编辑", [self.a, self.a], first),
            ("编辑", [self.a / "子目录", self.a], first),
            ("编辑", [self.a, self.a / "子目录"], first),
            ("编辑", [self.c, self.b / "子目录"], first),
            ("编辑", [self.home], first),
            ("编辑", [self.c, self.home / "不存在"], first),
        ]:
            with self.subTest(name=name, folders=folders, customer=customer):
                with self.assertRaises(ValueError):
                    self.save(name, *folders, customer_id=customer)
                self.assertEqual(before, self.snapshot())

    def test_storage_failure_rolls_back_renames_and_removed_folders(self):
        customer = self.save("原名", self.a, self.b)
        self.write(self.b, "图片.pdf", "绿色旧稿")
        self.scan()
        before = self.snapshot()
        self.db.execute("""CREATE TEMP TRIGGER reject_new_root BEFORE INSERT ON roots
                           BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
        with self.assertRaises((ValueError, sqlite3.Error)):
            self.save("新名", self.a, self.c, customer_id=customer)
        self.assertEqual(self.snapshot(), before)

    def test_remove_customer_only_cascades_its_indexes(self):
        customer = self.save("甲公司", self.a, self.b)
        other = self.save("乙公司", self.c)
        files = [self.write(folder, "包装.cdr", "绿色原稿") for folder in (self.a, self.b, self.c)]
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
        self.scan()
        library.remove_customer(self.db, customer)
        self.assertEqual(library.search(self.db, customer_id=customer)[1], 0)
        self.assertEqual(library.search(self.db, "原稿", customer_id=other)[1], 1)
        for table, rows in self.snapshot().items():
            self.assertEqual(len(rows), 1, table)
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in files], before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_due_at_twelve_hours_and_new_roots_do_not_postpone_others(self):
        start = 1_700_000_000
        self.assertEqual(worker.SYNC_SECONDS, 43_200)
        self.assertFalse(worker.due(self.db, start))
        customer = self.save("门店客户", self.a)
        self.assertTrue(worker.due(self.db, start))
        with patch.object(worker.time, "time", return_value=start):
            self.scan()
        self.assertFalse(worker.due(self.db, start + 43_199))
        self.assertTrue(worker.due(self.db, start + 43_200))
        self.save("门店客户", self.a, self.b, customer_id=customer)
        self.assertTrue(worker.due(self.db, start + 10))
        with patch.object(worker.time, "time", return_value=start + 10):
            self.scan([])
            self.assertTrue(worker.due(self.db, start + 10))
            self.scan([self.roots(customer)[self.b]])
        self.assertFalse(worker.due(self.db, start + 43_199))
        self.assertTrue(worker.due(self.db, start + 43_200))

    def test_interrupted_sync_does_not_restart_twelve_hour_timer(self):
        self.save("门店客户", self.a)
        self.write(self.a, "主稿.pdf", "待识别")
        stop = threading.Event()

        def cancel(path):
            stop.set()
            return self.extract(path)

        self.parser.side_effect = cancel
        worker.scan(self.index, stop, lambda *_: None)
        self.assertTrue(worker.due(self.db))
        self.assertEqual(library.counts(self.db)["pending"], 1)
        self.parser.side_effect = self.extract
        self.scan()
        self.assertFalse(worker.due(self.db))
        self.assertEqual(library.search(self.db, "待识别")[1], 1)

    def test_old_index_migrates_identically_named_roots_without_reparsing(self):
        # Recreate the pre-customer root schema in this test's empty temporary database.
        paths = [self.a / "原稿", self.b / "原稿"]
        with self.db:
            self.db.execute("DROP TABLE roots")
            self.db.execute("DROP TABLE customers")
            self.db.execute("""CREATE TABLE roots (id INTEGER PRIMARY KEY AUTOINCREMENT,
                                path TEXT UNIQUE NOT NULL, scanned INTEGER, error TEXT DEFAULT '')""")
            self.db.executemany("INSERT INTO roots(path) VALUES(?)", [(str(p),) for p in paths])
            self.db.execute("PRAGMA user_version=1")
        for p in paths:
            self.write(p, "同名.pdf", "绿色旧稿")
        # Populate the v1 file, page and image tables before adding customer IDs.
        for root in self.db.execute("SELECT * FROM roots").fetchall():
            library.discover(self.db, root, threading.Event(), lambda *_: None)
        for row in self.db.execute("SELECT * FROM files").fetchall():
            library.save_pages(self.db, row, *self.extract(row["path"]))
        self.db.close()
        for _ in range(2):  # Reopening the migrated catalogue must not duplicate customers.
            self.db = library.initialize(self.index)
            self.addCleanup(self.db.close)
            hits, total = library.search(self.db, "绿色旧稿", content_only=True)
            self.assertEqual(total, 2)
            self.assertEqual(len({h.data["customer_name"] for h in hits}), 2)
            self.assertEqual(self.db.execute("SELECT count(*) FROM customers").fetchone()[0], 2)
            self.assertEqual(self.db.execute("SELECT count(*) FROM visuals").fetchone()[0], 2)
            self.assertEqual(library.counts(self.db)["pending"], 0)
            self.db.close()


if __name__ == "__main__":
    unittest.main()
