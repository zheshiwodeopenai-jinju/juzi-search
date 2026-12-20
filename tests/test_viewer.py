"""Exercise the preview with generated artwork. No document reader is needed."""

import unittest

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from viewer import Viewer
from widgets import STYLE


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def setUp(self):
        self.pix = QPixmap(1600, 960)
        self.pix.fill(Qt.white)
        painter = QPainter(self.pix)
        painter.fillRect(0, 0, 800, 480, QColor("#224986"))
        painter.fillRect(800, 480, 800, 480, QColor("#168667"))
        painter.end()
        parts = {3: {1: [0, 0, .5, .5], 4: [.5, .5, 1, 1]}}
        self.d = Viewer(None, "示例展板.cdr", [1, 3, 5], 3, parts, matched=4)
        self.d.setAttribute(Qt.WA_DontShowOnScreen)
        self.d.resize(820, 570)
        self.requests = []
        self.d.request.connect(self.requests.append)
        self.d.show()
        self.app.processEvents()
        self.d.load(3)

    def tearDown(self):
        self.d.close()
        self.d.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def ready(self):
        self.d.set_image(3, self.pix)
        self.app.processEvents()
        return self.d.canvas

    def test_display_matched_part_and_whole_page_shortcuts(self):
        self.assertEqual(self.requests, [3])
        view = self.ready()
        self.assertTrue(self.d.rail.isVisible())
        self.assertEqual(view.part, 4)
        self.assertIn("命中", self.d.strip.currentItem().text())
        center = view.mapToScene(view.viewport().rect().center())
        self.assertLess((center - QPointF(1200, 720)).manhattanLength(), 7)
        scale = view.transform().m11()
        QTest.keyClick(self.d, Qt.Key_Up)
        self.assertEqual(view.part, 1)
        QTest.keyClick(self.d, Qt.Key_Up)
        self.assertEqual(view.part, 0)
        self.assertAlmostEqual(view.transform().m11() * 2, scale, places=3)
        QTest.keyClick(self.d, Qt.Key_Down)
        self.assertEqual(view.part, 1)
        self.assertEqual(self.requests, [3])

    def test_async_reply_race_page_navigation_and_two_page_limit(self):
        QTest.keyClick(self.d, Qt.Key_Right)
        self.assertEqual(self.requests, [3, 5])
        self.d.set_image(3, self.pix)
        self.assertIs(self.d.deck.currentWidget(), self.d.empty)
        self.d.set_image(5, self.pix)
        self.assertFalse(self.d.next.isEnabled())
        self.assertFalse(self.d.rail.isVisible())
        self.d.prev.click()
        self.ready()
        self.d.next.click()  # Cached.
        self.assertEqual(self.requests, [3, 5, 3])
        self.d.load(1)
        self.d.set_image(1, self.pix)
        self.assertFalse(self.d.prev.isEnabled())
        self.assertEqual(list(self.d._cache), [5, 1])
        self.d.next.click()
        self.assertEqual(self.requests, [3, 5, 3, 1, 3])

    def test_empty_preview_retry_and_invalid_part_fallback(self):
        self.d.set_image(3, QPixmap())
        self.assertIn("无法预览", self.d.status.text())
        self.assertFalse(self.d.plus.isEnabled())
        self.d.retry.click()
        self.assertEqual(self.requests, [3, 3])
        view = self.ready()
        self.d.select_part(999)
        self.assertEqual(view.part, 0)
        self.assertTrue(self.d.plus.isEnabled())

    def test_text_hit_missing_from_rendered_pages_is_still_requested(self):
        d = Viewer(None, "文字命中页.pdf", [1, 4], 2, {})
        self.addCleanup(d.deleteLater)
        requests = []
        d.request.connect(requests.append)
        d.load(2)
        self.assertEqual(requests, [2])
        self.assertEqual(d.pages, [1, 2, 4])
        d.turn(1)
        self.assertEqual(requests[-1], 4)
        self.assertIn("第 4 页", d.counter.text())

    def test_cursor_zoom_hand_drag_and_fit(self):
        view = self.ready()
        viewport = view.viewport()
        pos = viewport.rect().center() + QPoint(78, 35)
        old = view.mapToScene(pos)
        scale = view.transform().m11()
        wheel = QWheelEvent(QPointF(pos), QPointF(viewport.mapToGlobal(pos)), QPoint(),
                            QPoint(0, 120), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        self.app.sendEvent(viewport, wheel)
        self.assertGreater(view.transform().m11(), scale)
        self.assertLess((old - view.mapToScene(pos)).manhattanLength(), 7)
        before = view.mapToScene(pos)
        new = pos + QPoint(35, 20)
        for kind, local, button, pressed in [
                (QEvent.MouseButtonPress, pos, Qt.LeftButton, Qt.LeftButton),
                (QEvent.MouseMove, new, Qt.NoButton, Qt.LeftButton),
                (QEvent.MouseButtonRelease, new, Qt.LeftButton, Qt.NoButton)]:
            event = QMouseEvent(kind, QPointF(local), QPointF(viewport.mapToGlobal(local)),
                                button, pressed, Qt.NoModifier)
            self.app.sendEvent(viewport, event)
        self.assertLess((before - view.mapToScene(new)).manhattanLength(), 7)
        self.d.fit.click()
        self.assertAlmostEqual(view.transform().m11(), scale)
        self.assertTrue(view.fitting)
        QTest.keyClick(self.d, Qt.Key_1)
        self.assertEqual(self.d.percent.text(), "100%")
        QTest.keyClick(self.d, Qt.Key_0)
        self.assertAlmostEqual(view.transform().m11(), scale)

    def test_double_click_uses_actual_design_number(self):
        view = self.ready()
        self.d.select_part(0)
        point = view.mapFromScene(view.rects[4].center())
        QTest.mouseDClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        self.assertEqual(view.part, 4)
        QTest.mouseDClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        self.assertEqual(view.part, 0)


if __name__ == "__main__":
    unittest.main()
