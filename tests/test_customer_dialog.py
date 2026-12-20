"""Exercise the real Qt widgets on Windows without displaying test windows."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from customer_dialog import CustomerDialog, _key, _overlap
from widgets import STYLE


class CustomerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.paths = [self.home / name for name in ("店招", "宣传画册", "海报")]
        for path in self.paths:
            path.mkdir()

    def dialog(self, **kwargs):
        dialog = CustomerDialog(None, **kwargs)
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        dialog.show()
        self.app.processEvents()

        def dispose():
            dialog.close()
            dialog.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

        self.addCleanup(dispose)
        return dialog

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(15)
        self.assertTrue(condition())

    def test_real_tree_ctrl_selection_append_path_and_remove_multiple(self):
        d = self.dialog()
        root = d.model.setRootPath(str(self.home))
        d.tree.setRootIndex(root)
        self.wait_for(lambda: d.model.rowCount(root) == 3)
        for row in (0, 1):
            index = d.model.index(row, 0, root)
            QTest.mouseClick(d.tree.viewport(), Qt.LeftButton,
                             Qt.ControlModifier if row else Qt.NoModifier,
                             d.tree.visualRect(index).center())
        self.assertEqual(len(d.tree.selectionModel().selectedRows()), 2)
        d.add.click()
        self.wait_for(lambda: len(d.folders) == 2)
        remaining, = set(map(str, self.paths)) - set(d.folders)
        d.path_input.setText('"' + remaining + '"')
        QTest.keyClick(d.path_input, Qt.Key_Return)
        self.wait_for(lambda: len(d.folders) == 3)
        d.chosen.item(0).setSelected(True)
        d.chosen.item(1).setSelected(True)
        d.remove.click()
        self.assertEqual(d.folders, [remaining])
        self.assertTrue(all(path.is_dir() for path in self.paths))
        d.name_input.setText("  云岭书店  ")
        d.save.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        self.assertEqual(d.name, "云岭书店")

    def test_drop_multiple_folders_preserves_sources(self):
        d = self.dialog()
        source = self.paths[0] / "订单.pdf"
        source.write_bytes(b"original")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in [*self.paths, source]])
        actions = Qt.CopyAction | Qt.MoveAction
        enter = QDragEnterEvent(QPoint(15, 10), actions, mime, Qt.LeftButton, Qt.NoModifier)
        drop = QDropEvent(QPointF(15, 10), actions, mime, Qt.LeftButton, Qt.NoModifier)
        for event in (enter, drop):
            event.setDropAction(Qt.MoveAction)
            self.app.sendEvent(d, event)
            self.assertTrue(event.isAccepted())
            self.assertEqual(event.dropAction(), Qt.CopyAction)
        self.wait_for(lambda: not d._busy)
        self.assertEqual(d.folders, list(map(str, self.paths)))
        self.assertIn("无法访问", d.notice.text())
        self.assertEqual(source.read_bytes(), b"original")

    def test_reject_repeated_nested_and_other_customers_folders(self):
        first, reserved, sibling = self.paths
        child = first / "子文件夹"
        child.mkdir()
        d = self.dialog(name="老客户", folders=[first], others=[str(reserved)])
        d.add_folders([first, child, reserved, self.home, sibling])
        self.wait_for(lambda: not d._busy)
        self.assertEqual(d.folders, [str(first), str(sibling)])
        for reason in ("已添加", "包含关系", "其他客户"):
            self.assertIn(reason, d.notice.toolTip())
        if os.name == "nt":
            self.assertTrue(_overlap(_key(r"\\example\share"), _key(r"\\EXAMPLE\SHARE\子目录")))
            self.assertFalse(_overlap(_key(r"D:\门店"), _key(r"E:\门店")))
        self.assertFalse(_overlap(_key(str(first)), _key(str(first) + "2")))

    def test_edit_preserves_offline_directory_and_requires_both_fields(self):
        offline = str(self.home / "离线硬盘")
        d = self.dialog(name="门店", folders=[offline])
        d.name_input.setText("  ")
        d.save.click()
        self.assertIn("客户名称", d.notice.text())
        d.name_input.setText("改名后")
        d.save.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        self.assertEqual(d.folders, [offline])
        empty = self.dialog()
        empty.name_input.setText("新客户")
        empty.save.click()
        self.assertNotEqual(empty.result(), QDialog.Accepted)
        self.assertIn("至少", empty.notice.text())

    def test_network_check_can_be_skipped_without_late_updates(self):
        d = self.dialog(name="书店", folders=[self.paths[0]])
        started, resume, finished = threading.Event(), threading.Event(), threading.Event()

        def delayed(paths, ticket, result):
            started.set()
            resume.wait(3)
            result.emit(ticket, [(paths[0], paths[0])])
            finished.set()

        with patch("customer_dialog._resolve", delayed):
            d.add_folders([self.paths[1]])
            self.wait_for(started.is_set)
            self.assertFalse(d.save.isEnabled())
            d.skip.click()
            self.assertTrue(d.save.isEnabled())
            resume.set()
            self.wait_for(finished.is_set)
            self.app.processEvents()
            self.assertEqual(d.folders, [str(self.paths[0])])


if __name__ == "__main__":
    unittest.main()
