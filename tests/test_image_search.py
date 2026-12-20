"""Exercise image retrieval and the real Qt drop / Ctrl+V events without touching the OS clipboard."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf
import library
from visual import feature


def page(text, color):
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=560, height=350)
        p.draw_rect((0, 0, 560, 350), fill=color)
        p.insert_text((40, 160), text, color=(1, 1, 1), fontsize=46, fontname="china-s")
        return p.get_pixmap().tobytes("png")


class ImageLibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.base = self.home / "测试"
        self.base.mkdir()
        self.index = self.home / "test.sqlite3"
        self.db = library.initialize(self.index)
        self.addCleanup(self.db.close)
        self.rid = library.add_root(self.db, self.base)
        self.a = page("春日茶会", (0.2, 0.65, 0.43))
        self.b = page("全城热卖", (0.95, 0.15, 0.2))
        self.c = page("品牌设计工作室", (0.1, 0.2, 0.8))
        for name in ("甲/a.pdf", "甲/b.cdr", "乙/c.pdf"):
            path = self.base / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"test")
        import threading
        library.discover(self.db, self.db.execute("SELECT * FROM roots").fetchone(),
                         threading.Event(), lambda *a: None)
        for row in self.db.execute("SELECT * FROM files").fetchall():
            images = {"a": [self.a, self.c], "b": [self.b], "c": [self.a]}[row["name"][0]]
            library.save_pages(self.db, row, [(1, "测试文本")], "",
                               [(i, feature(png)) for i, png in enumerate(images, 1)])

    def test_best_page_filters_folder_rank_and_invalidation(self):
        db = library.connect(self.index)
        self.addCleanup(db.close)
        cache = library.VisualRanking()
        cache.update(db, self.c, lambda:False)
        hits, total = library.search(db, visual=True)
        self.assertEqual(total, 3)
        self.assertEqual(hits[0].data["name"], "a.pdf")
        self.assertEqual(hits[0].page, 2)
        self.assertEqual(hits[0].score, 100)
        self.assertGreaterEqual(hits[1].score, hits[2].score)
        self.assertEqual(library.search(db, "甲", visual=True, kind="CDR")[1], 1)
        groups, total = library.search(db, visual=True, grouped=True)
        self.assertEqual(total, 2)
        self.assertEqual((groups[0].matches, groups[0].page, groups[0].score), (2, 2, 100))
        self.assertEqual(library.search(db, visual=True, limit=1, offset=1)[0][0].score, hits[1].score)
        library.forget(self.db, self.rid)
        cache.update(db, self.c, lambda:False)
        self.assertEqual(db.execute("SELECT count(*) FROM visuals").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT count(*) FROM ranked").fetchone()[0], 0)

    def test_match_inside_cdr_and_discard_parts_after_change(self):
        db = self.db
        item = db.execute("SELECT * FROM files WHERE kind='CDR'").fetchone()
        details = {"source": "VDR", "parts": [
            (3, 1, [0, 0, .5, 1], feature(self.a), "春日茶会"),
            (3, 2, [.5, 0, 1, 1], feature(self.c), "右边招牌")]}
        library.save_pages(db, item, [(3, "春日茶会\n右边招牌")], "", [(3,feature(self.b))], details)
        hits, total = library.search(db, "右边 招牌", content_only=True)
        self.assertEqual((total, hits[0].page, hits[0].part), (1, 3, 2))
        self.assertIn("分稿 2", hits[0].source)
        library.VisualRanking().update(db, self.c, lambda: False)
        hits, total = library.search(db, kind="CDR", visual=True)
        self.assertEqual((total,hits[0].page,hits[0].part,hits[0].score), (1,3,2,100))
        with db:
            db.execute("UPDATE files SET size=size+1 WHERE id=?", (item["id"],))
        for table in ("artwork", "inspection", "contents", "visuals"):
            self.assertIsNone(db.execute(f"SELECT 1 FROM {table} WHERE file_id=?", (item["id"],)).fetchone())

    def test_cdr_first_nonblank_sheet_and_dialog_navigation(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QTimer
        from PySide6.QtTest import QTest
        from ui import Window
        app = QApplication.instance() or QApplication([])
        item = self.db.execute("SELECT * FROM files WHERE kind='CDR'").fetchone()
        details = {"source": "VDR", "parts": [
            (2, 1, [0, 0, .5, 1], feature(self.a), "春日茶会"),
            (2, 2, [.5, 0, 1, 1], feature(self.c), "右边招牌")]}
        library.save_pages(self.db, item, [(2, "春日茶会\n右边招牌")], "", [(2,feature(self.b))], details)
        with patch("worker.Parser.call", return_value=self.b):
            window = Window(self.index)
            window.auto.setChecked(False)
            window.show()
            def wait(condition):
                deadline = time.monotonic()+6
                while not condition() and time.monotonic() < deadline:
                    QTest.qWait(15)
                self.assertTrue(condition())
            try:
                window._filter("CDR")
                wait(lambda: window._hit() and window._hit().page==2 and window.original_pix)
                self.assertIn("2 个分稿", window.inspect.text())
                window.query.setText("右边招牌")
                wait(lambda: window._hit() and window._hit().part==2)
                result = []
                def verify_dialog():
                    dlg = window.viewer
                    if dlg:
                        result.append((dlg.page, dlg.canvas.part, dlg.strip.count()))
                        dlg.select_part(0)
                        result.append(dlg.canvas.part)
                        dlg.reject()
                QTimer.singleShot(220, verify_dialog)
                window.inspect.click()
                self.assertEqual(result, [(2,2,3),0])
            finally:
                window.close()
                app.processEvents()

    def test_window_paste_and_drag(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtCore import Qt, QMimeData, QPoint, QPointF, QUrl
        from PySide6.QtGui import QImage, QDragEnterEvent, QDropEvent
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from ui import Window, STYLE
        app = QApplication.instance() or QApplication([])
        if app.platformName() != "offscreen":
            self.skipTest("Only use an isolated clipboard")
        app.setStyleSheet(STYLE)
        with patch("worker.Parser.call", return_value=self.a):
            window = Window(self.index)
            try:
                window.auto.setChecked(False)
                window.resize(1200, 800)
                window.show()
                window.activateWindow()
                window.query.setFocus()

                def wait(condition):
                    deadline = time.monotonic()+5
                    while not condition() and time.monotonic() < deadline:
                        QTest.qWait(15)
                    self.assertTrue(condition())
                wait(lambda: window.view.count() == 3 and window.isActiveWindow())
                app.clipboard().setImage(QImage.fromData(self.c))
                QTest.keyClick(window.query, Qt.Key_V, Qt.ControlModifier)
                wait(lambda: window._hit() and window._hit().score == 100 and window._hit().page == 2)
                ref = self.home / "红色.png"
                ref.write_bytes(self.b)
                mime = QMimeData()
                mime.setUrls([QUrl.fromLocalFile(str(ref))])
                drag = QDragEnterEvent(QPoint(200, 100), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
                app.sendEvent(window, drag)
                self.assertTrue(drag.isAccepted())
                drop = QDropEvent(QPointF(200,100), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
                app.sendEvent(window, drop)
                self.assertTrue(drop.isAccepted())
                wait(lambda: window.view.item(0).data(Qt.UserRole).data["name"] == "b.cdr")
                window._clear_image()
                wait(lambda: window._hit().score is None)
                app.clipboard().setText("测试")
                QTest.keyClick(window.query, Qt.Key_V, Qt.ControlModifier)
                self.assertEqual(window.query.text(), "测试")
            finally:
                window.close()
                app.processEvents()
