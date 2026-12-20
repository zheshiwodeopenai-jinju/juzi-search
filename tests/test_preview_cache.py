import os
import queue
import tempfile
import threading
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import pymupdf
from PIL import Image

import library
from preview_cache import PreviewCache, prefix
import worker


class PreviewCacheTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.db_path = self.home / "index.sqlite3"
        self.cache = PreviewCache(self.db_path)
        self.key = (str(self.home/"客户 1.cdr"), 123, 1000, 1)
        output = BytesIO()
        Image.new("RGB",(54,54),"red").save(output,"PNG")
        self.png = output.getvalue()

    def test_per_document_page_version_and_stale_cleanup(self):
        first = self.key
        second = first[:3]+(2,)
        edited = (first[0],first[1]+1,first[2],1)
        self.assertTrue(self.cache.write(first, self.png))
        self.assertTrue(self.cache.write(second, self.png))
        reopened = PreviewCache(self.db_path)
        self.assertEqual(reopened.read(first), self.png)
        self.assertFalse(reopened.read(edited))
        self.assertFalse(reopened.read((first[0],first[1],first[2]+1,1)))
        self.assertFalse(reopened.read(first[:3]+(3,)))
        reopened.write(edited, self.png)
        reopened.prune({prefix(edited)})
        self.assertFalse(reopened.read(first))
        self.assertFalse(reopened.read(second))
        self.assertEqual(reopened.read(edited), self.png)
        reopened.prune(limit=0)
        self.assertFalse(reopened.read(edited))

    def test_broken_png_is_a_miss(self):
        self.assertFalse(self.cache.write(self.key, b"partial"))
        self.cache.write(self.key, self.png)
        self.cache.location(self.key).write_bytes(self.png[:-1])
        self.assertFalse(self.cache.read(self.key))

    def test_page_hits_bypass_busy_renderer_and_join_duplicate_requests(self):
        library.initialize(self.db_path).close()
        started, release = threading.Event(), threading.Event()
        receiver = Mock()
        responses = queue.Queue()
        receiver.preview.emit.side_effect = responses.put
        def slow(*args):
            started.set()
            release.wait(6)
            return self.png
        with patch.object(worker.Parser,"call",side_effect=slow) as render:
            background = worker.Background(self.db_path, receiver)
            try:
                background.request_preview(self.key)
                self.assertTrue(started.wait(3))
                background.request_preview(self.key)
                another = (self.key[0],2,456,2)
                self.cache.write(another,self.png)
                background.request_preview(another)
                key,image = responses.get(timeout=3)
                self.assertEqual(another,key)
                self.assertEqual(image.width(),54)
                render.assert_called_once()
            finally:
                release.set()
                background.close()
            self.assertTrue(responses.empty())

    def test_sync_keeps_large_renders_and_does_not_reopen_the_file(self):
        file = self.home/"试稿.pdf"
        with pymupdf.open() as pdf:
            p=pdf.new_page(width=1200,height=700)
            p.insert_text((24,50),"print")
            pdf.save(file)
        worker._extract(str(file),self.cache)
        stat=file.stat()
        key=(str(file),stat.st_mtime_ns,stat.st_size,1)
        with Image.open(BytesIO(self.cache.read(key))) as img:
            self.assertEqual(max(img.size),1920)

    def test_self_test_output_errors_do_not_escape_to_desktop(self):
        bad=self.home/"missing"/"report.json"
        self.assertEqual(worker.self_test(self.home,bad),2)
        if os.name=="nt":
            self.assertEqual(worker.self_test(self.home,r"C:UsersBroken\report.json"),2)
        self.assertFalse(bad.exists())
