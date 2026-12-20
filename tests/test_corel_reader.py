"""Isolated reader tests. No installed CorelDRAW instance is contacted."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import corel_reader as corel


def collection(*items):
    return SimpleNamespace(Count=len(items), Item=lambda n: items[n - 1])


class CorelReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "设计稿.cdr"
        self.path.write_bytes(b"scratch fixture")
        self.app = app = Mock(Visible=False)
        app.Documents.Count = 0
        self.doc = doc = Mock()
        self.desktop = Mock(Visible=True, IsSpecialLayer=True, IsDesktopLayer=True,
                            Editable=False, Printable=False)
        self.desktop.Shapes.Count = 1
        self.guides = Mock(Visible=True, IsSpecialLayer=True, IsDesktopLayer=False)
        self.hidden = Mock(Visible=False, IsSpecialLayer=False)
        layers = collection(self.guides, self.desktop, self.hidden)
        self.first, self.second = Mock(AllLayers=layers), Mock(AllLayers=layers)
        doc.Pages = collection(self.first, self.second)
        app.OpenDocumentAsCopy.side_effect = self.open_copy
        app.OpenDocument.side_effect = self.open_copy
        doc.Close.side_effect = lambda: setattr(app.Documents, "Count", 0)
        app.CreateShapeRange.return_value = self.shapes = Mock(Count=1, SizeWidth=4, SizeHeight=2)
        story = Mock()
        story.Text.Story.Text = "海报\r文字"
        self.shapes.Shapes.FindShapes.return_value = collection(story)
        doc.ExportBitmap.side_effect = self.export
        for mock in [
            patch.object(corel, "_session", return_value=(app, 55)),
            patch.object(corel, "_pid", return_value=55),
            patch.object(corel, "_local", SimpleNamespace()),
            patch.dict(os.environ, LOCALAPPDATA=temp.name),
        ]:
            mock.start()
            self.addCleanup(mock.stop)

    def open_copy(self, filename, options=None):
        self.opened = Path(filename)
        self.copied_data = self.opened.read_bytes()
        self.app.Documents.Count = 1
        return self.doc

    @staticmethod
    def export(filename, *args):
        result = Mock()
        result.Finish.side_effect = lambda: Path(filename).write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        return result

    def test_multisheet_text_desktop_and_full_bounds_use_scratch_copy(self):
        images = {}
        pages, note = corel.read_corel(self.path, images.__setitem__)
        self.assertEqual(note, "")
        self.assertEqual(pages, [(1, "海报\n文字"), (2, "海报\n文字")])
        self.assertEqual(list(images), [1, 2])
        self.assertEqual(self.copied_data, self.path.read_bytes())
        self.assertNotEqual(self.opened, self.path)
        self.assertFalse(self.opened.exists())
        self.assertEqual(self.shapes.AddRange.call_count, 2)
        self.shapes.AddRange.assert_called_with(self.desktop.Shapes.All.return_value)
        self.assertTrue(self.desktop.Printable and self.desktop.Editable)
        self.guides.Shapes.All.assert_not_called()
        self.hidden.Shapes.All.assert_not_called()
        self.assertEqual(self.doc.ExportBitmap.call_args.args[1:6], (802, 2, 4, 3072, 1536))
        self.shapes.Shapes.FindShapes.assert_called_with("", 6, True)
        self.doc.Close.assert_called_once()
        self.doc.Save.assert_not_called()
        self.doc.SaveAs.assert_not_called()

    def test_legacy_ai_target_keeps_page_number(self):
        path = self.path.with_suffix(".ai")
        path.write_bytes(b"%!PS-Adobe-3.0")
        images = {}
        pages, note = corel.read_corel(path, images.__setitem__, 2)
        self.assertEqual(note, "")
        self.assertEqual(pages, [(2, "海报\n文字")])
        self.assertEqual(list(images), [2])
        self.assertEqual(self.opened.suffix, ".ai")
        self.app.OpenDocumentAsCopy.assert_not_called()
        self.app.OpenDocument.assert_called_once()
        self.first.Activate.assert_not_called()
        self.second.Activate.assert_called_once()

    def test_missing_page_never_returns_cover(self):
        sink = Mock()
        pages, note = corel.read_corel(self.path, sink, 3)
        self.assertEqual(pages, [])
        self.assertIn("第 3 页", note)
        sink.assert_not_called()
        self.doc.Close.assert_called_once()

    def test_sink_failure_preserves_native_text_and_other_pages(self):
        sink = Mock(side_effect=[OSError(), None])
        pages, note = corel.read_corel(self.path, sink)
        self.assertEqual([n for n, _ in pages], [1, 2])
        self.assertIn("第 1 页", note)
        self.assertEqual(sink.call_count, 2)
        self.doc.Close.assert_called_once()

    def test_visible_or_busy_instance_is_never_opened_or_quit(self):
        for visible, count in [(True, 0), (False, 1)]:
            self.app.Visible = visible
            self.app.Documents.Count = count
            pages, note = corel.read_corel(self.path, Mock())
            self.assertFalse(pages)
            self.assertTrue(note)
            corel._local.session = self.app, 55
            corel.close_corel()
        self.app.OpenDocumentAsCopy.assert_not_called()
        self.app.Quit.assert_not_called()
        self.doc.Close.assert_not_called()

    def test_user_taking_over_an_instance_stops_processing_without_closing(self):
        def take_over(*args):
            self.app.Visible = True
        pages, note = corel.read_corel(self.path, take_over)
        self.assertEqual([n for n, _ in pages], [1])
        self.assertIn("停止", note)
        self.doc.Close.assert_not_called()
        self.app.Quit.assert_not_called()

    def test_only_our_same_invisible_idle_process_can_be_reclaimed(self):
        events = Mock(WAIT_OBJECT_0=0, WAIT_ABANDONED=128)
        events.WaitForSingleObject.return_value = 0
        with patch.dict(sys.modules, win32event=events), \
                patch.object(corel, "_identity", return_value="55 44 birth") as identity:
            def claim(existing=True):
                return corel._claim(self.app, 55, "mock", {55} if existing else set())

            self.assertFalse(claim())  # Existing process with no ownership record.
            self.assertTrue(claim(False))
            corel._local.session = self.app, 55
            corel.close_corel()
            events.ReleaseMutex.assert_called_once()
            self.app.Quit.assert_called_once()
            events.WaitForSingleObject.return_value = 258  # Other parser owns the lease.
            self.assertFalse(claim())
            events.WaitForSingleObject.return_value = 0
            identity.return_value = "55 44 another-birth"
            self.assertFalse(claim())
            identity.return_value = "55 44 birth"
            self.assertTrue(claim())
            corel._local.session = self.app, 55
            self.app.Visible = True
            corel.close_corel()
            self.app.Quit.assert_called_once()
            self.app.Visible = False
            self.assertFalse(claim())  # User adoption voids ownership.


if __name__ == "__main__":
    unittest.main()
