"""Run parsers outside the user interface so a bad document cannot crash the library."""
import multiprocessing as mp
import os
from pathlib import Path
import queue
import threading
import tempfile
import time

import library
from preview_cache import PreviewCache, file_key, prefix


def _preview(path, page):
    if path.lower().endswith((".cdr", ".ai", ".psd")):
        from full_art import preview
        return preview(path, page)
    import pymupdf
    with pymupdf.open(path) as doc:
        if doc.needs_pass or not doc.is_pdf:
            return b""
        p = doc[page - 1]
        scale = min(4, 1920 / max(p.rect.width, p.rect.height))
        return p.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")


def _extract(path, cache=None):
    retain = None
    if cache is not None:
        st = os.stat(path)
        identity = (path, st.st_mtime_ns, st.st_size)
        def retain(number, png):
            cache.write(identity+(number,), png)
    if path.lower().endswith((".cdr", ".ai", ".psd")):
        from full_art import extract
        return extract(path, retain)
    from pdf_reader import ocr_image
    images = []

    def store(number, png):
        from visual import feature
        images.append((number, feature(png)))
        if retain:
            retain(number, png)

    from pdf_reader import read_pdf as read
    if path.startswith("\\\\"):
        import shutil
        with tempfile.TemporaryDirectory(prefix="scan-pdf-") as tmp:
            local = Path(tmp) / "document.pdf"
            with open(path, "rb") as source, local.open("wb") as dest:
                shutil.copyfileobj(source, dest, length=2*1024*1024)
            pages, note = read(str(local), ocr=ocr_image, image_sink=store, retain_preview=bool(retain))
    else:
        pages, note = read(path, ocr=ocr_image, image_sink=store, retain_preview=bool(retain))
    return pages, note, images


def _parser(channel, private_temp=None, db_path=None):
    cache = PreviewCache(db_path) if db_path else None
    drawing = None
    if private_temp:
        tempfile.tempdir = private_temp
    try:
        while True:
            command = channel.recv()
            if command is None:
                return
            path, page = command
            try:
                if page and path.lower().endswith(".cdr"):
                    if drawing is None:
                        from full_art import PreviewSession
                        drawing = PreviewSession()
                    data = drawing.get(path, page)
                else:
                    if drawing is not None:
                        drawing.close()
                        drawing = None
                    data = _preview(path, page) if page else _extract(path, cache)
            except Exception as exc:
                data = b"" if page else ([], "读取异常 · " + (str(exc) or type(exc).__name__)[:150])
            channel.send(data)
    except (EOFError, OSError):
        return
    finally:
        channel.close()
        if drawing is not None:
            drawing.close()
        import sys
        if "cdr_reader" in sys.modules:
            sys.modules["cdr_reader"].close_vdr()
        if "corel_reader" in sys.modules:
            sys.modules["corel_reader"].close_corel()


def _time_limit(path, page):
    """Large signs and multi-page booklets can take many minutes to OCR."""
    try:
        mb = os.stat(path).st_size / 1048576
    except OSError:
        mb = 0
    if page:
        return 300 + min(1800, mb * 1.5)
    sheets = 1
    if str(path).lower().endswith(".cdr"):
        import zipfile
        try:
            with zipfile.ZipFile(path) as z:
                sheets = max(1, sum(i.filename.lower().startswith("content/data/page")
                                    and i.filename.lower().endswith(".dat") for i in z.infolist()))
        except (OSError, ValueError, zipfile.BadZipFile):
            pass
    base = 1500 if str(path).lower().endswith((".pdf", ".ai")) else 360
    return base + min(1800, mb * 1.5) + min(7200, (sheets - 1) * 30)


class Parser:
    def __init__(self, stop, db_path=None):
        self.stop = stop
        self.db_path = db_path
        self.process = self.channel = None
        self.tasks = 0
        self.folder = None
        self.skip = None
        self.corel_possible = False

    def call(self, path, page=0):
        if not self.process or self.tasks >= 150:
            self.close()
            self.channel, child = mp.Pipe()
            self.folder = tempfile.TemporaryDirectory(prefix="design-reader-", ignore_cleanup_errors=True)
            self.process = mp.Process(target=_parser, args=(child, self.folder.name, self.db_path), daemon=True)
            self.process.start()
            child.close()
            self.tasks = 0
            self.corel_possible = False
        if not self.corel_possible and path.lower().endswith((".ai", ".cdr")):
            from cdr_reader import find_vdr
            self.corel_possible = path.lower().endswith(".ai") or not find_vdr()
        self.tasks += 1
        try:
            self.channel.send((path, page))
            end = time.monotonic() + _time_limit(path, page)
            while not self.stop.is_set():
                if self.channel.poll(.15):
                    return self.channel.recv()
                # An external CorelDRAW session needs its owning thread to close
                # the scratch drawing and release COM before the parser exits.
                if page and not self.corel_possible and self.skip and self.skip():
                    break
                if time.monotonic() > end:
                    break
            self.close(abort=True)
            return b"" if page else ([], "识别超时，可选择文件重新识别")
        except (EOFError, OSError):
            self.close(abort=True)
            return b"" if page else ([], "识别进程意外退出，可重新识别")

    def close(self, abort=False):
        if self.process:
            if not abort or self.corel_possible:
                try:
                    self.channel.send(None)
                except OSError:
                    pass
                if abort and self.corel_possible:
                    # Drain a pending PNG so child.send() can return.
                    try:
                        if self.channel.poll(2):
                            self.channel.recv()
                    except (EOFError, OSError):
                        pass
                self.process.join(8 if self.corel_possible else 2)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(1)
            self.channel.close()
            self.process = self.channel = None
            if self.folder:
                self.folder.cleanup()
                self.folder = None


SYNC_SECONDS = 12 * 3600


def due(db, now=None):
    now = time.time() if now is None else now
    return bool(db.execute(
        "SELECT 1 FROM roots WHERE synced IS NULL OR synced<=? LIMIT 1", (int(now)-SYNC_SECONDS,)
    ).fetchone())


def scan(db_path, stop, report, root_ids=None):
    parser = Parser(stop, db_path)
    db = library.connect(db_path)
    try:
        roots = db.execute("SELECT * FROM roots ORDER BY id").fetchall()
        if root_ids is not None:
            targets = set(root_ids)
            roots = [r for r in roots if r["id"] in targets]
        available = []
        for root in roots:
            if stop.is_set():
                return
            complete = library.discover(db, root, stop, report)
            if complete or os.path.isdir(root["path"]):
                available.append(root["id"])
        if stop.is_set():
            return
        placeholders = ",".join("?" for _ in available)
        pending = db.execute("SELECT id, path, size, modified FROM files WHERE state='pending' "
                             f"AND root IN ({placeholders}) ORDER BY modified DESC", available).fetchall()
        for i, row in enumerate(pending):
            if stop.is_set():
                return
            report("识别图文", i, len(pending), row["path"])
            parsed = parser.call(row["path"])
            if stop.is_set():
                return
            library.save_pages(db, row, *parsed)
        if not stop.is_set():
            with db:
                now = int(time.time())
                db.executemany("UPDATE roots SET synced=? WHERE id=?", [(now, r["id"]) for r in roots])
            PreviewCache(db_path).prune({prefix(file_key(r)) for r in db.execute(
                "SELECT path,size,modified FROM files")})
            report("已完成", len(pending), len(pending), "")
    finally:
        parser.close(abort=stop.is_set())
        db.close()


class Background:
    """Only emit results of the newest request. SQLite and preview work use separate threads."""
    def __init__(self, db_path, receiver):
        self.path = db_path
        self.receiver = receiver
        self.stop = threading.Event()
        self.queries, self.previews = queue.Queue(), queue.Queue()
        self.cache = PreviewCache(db_path)
        self.requests = queue.Queue()
        self.wanted = None
        self.scanning = False
        self.cancel_scan = threading.Event()
        self.jobs = []
        self._run(self._query_loop)
        self._run(self._lookup_loop)
        self._run(self._preview_loop)

    def _run(self, target):
        job = threading.Thread(target=target, daemon=True)
        self.jobs = [t for t in self.jobs if t.is_alive()] + [job]
        job.start()

    def begin(self, root_ids=None):
        if self.scanning:
            return
        self.cancel_scan.clear()
        self.scanning = True
        self._run(lambda: self._scan(root_ids))

    def _scan(self, root_ids):
        err = ""
        try:
            scan(self.path, self.cancel_scan, lambda *data: self.receiver.progress.emit(data), root_ids)
        except Exception as exc:
            err = str(exc)
        finally:
            if not self.stop.is_set():
                self.receiver.completed.emit(err)

    def _query_loop(self):
        db = library.connect(self.path)
        ranking = library.VisualRanking()
        try:
            while not self.stop.is_set():
                job = self.queries.get()
                if job is None:
                    break
                token, args = job
                if not self.queries.empty():
                    continue
                db.set_progress_handler(lambda: int(not self.queries.empty()), 4000)
                try:
                    image = args.pop("image", None)
                    ranking.update(db, image, lambda: not self.queries.empty())
                    result = library.search(db, visual=bool(image), **args)
                    self.receiver.results.emit((token, result, ""))
                except Exception as exc:
                    if self.queries.empty():
                        self.receiver.results.emit((token, ([], 0), str(exc)))
                finally:
                    db.set_progress_handler(None, 0)
        finally:
            db.close()

    def request_preview(self, key):
        # Both the panel and the viewer request the same versioned page.
        if self.wanted != key:
            self.wanted = key
            if key is not None:
                self.requests.put(key)

    def _lookup_loop(self):
        # A network read or busy VDR must never block a disk hit.
        from PySide6.QtGui import QImage
        while not self.stop.is_set():
            key = self.requests.get()
            if key is None:
                break
            if key != self.wanted:
                continue
            data = self.cache.read(key)
            image = QImage.fromData(data) if data else QImage()
            if self.stop.is_set() or key != self.wanted:
                continue
            if image.isNull():
                # Skip transient selections before starting an expensive network render.
                if self.stop.wait(.28 if key[2] > 200_000_000 else .07) or self.wanted != key:
                    continue
                self.previews.put(key)
            else:
                self.receiver.preview.emit((key, image))

    def _preview_loop(self):
        from PySide6.QtGui import QImage
        parser = Parser(self.stop)
        try:
            while not self.stop.is_set():
                try:
                    job = self.previews.get(timeout=45)
                except queue.Empty:
                    parser.close()
                    continue
                if job is None:
                    break
                if job != self.wanted:
                    continue
                path, modified, size, page = job
                parser.skip = lambda: self.wanted is None or self.wanted[:3] != job[:3]
                try:
                    # The entry may have appeared during a concurrent index pass.
                    value = self.cache.read(job)
                    image = QImage.fromData(value) if value else QImage()
                    if image.isNull():
                        value = parser.call(path, page)
                        image = QImage.fromData(value) if value else QImage()
                        if not self.stop.is_set() and job == self.wanted:
                            self.receiver.preview.emit((job, image))
                        if not image.isNull():
                            try:
                                st = os.stat(path)
                                if (st.st_mtime_ns, st.st_size) == (modified, size):
                                    self.cache.write(job, value)
                            except OSError:
                                pass
                        continue
                except Exception:
                    image = QImage()
                if not self.stop.is_set() and job == self.wanted:
                    self.receiver.preview.emit((job, image))
        finally:
            parser.close(abort=self.stop.is_set())

    def close(self):
        self.stop.set()
        self.cancel_scan.set()
        self.queries.put(None)
        self.requests.put(None)
        self.previews.put(None)
        for t in self.jobs:
            t.join(.65)


def self_test(folder, report):
    """Use a disposable catalogue for offline acceptance tests. Never touch the user's library."""
    import json
    import tempfile
    import traceback
    # This is a non-interactive diagnostic. Never open a PyInstaller crash
    # window if an automation passed an invalid drive-relative / missing path.
    report = Path(report)
    if (report.drive and not report.is_absolute()) or not report.parent.is_dir() or not Path(folder).is_dir():
        return 2
    data = {}
    try:
        from cdr_reader import find_vdr
        from pdf_reader import ocr_available
        data.update(ocr=ocr_available(), vdr=str(find_vdr() or ""))
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "test.sqlite"
            db = library.initialize(db_path)
            try:
                library.add_root(db, folder)
                scan(db_path, threading.Event(), lambda *args: None)
                hits, total = library.search(db)
                data["total"] = total
                data["indexed_pages"] = db.execute("SELECT count(*) FROM visuals").fetchone()[0]
                data["cached_pages"] = len(list(PreviewCache(db_path).root.rglob("*.png")))
                data["files"] = []
                parser = Parser(threading.Event())
                try:
                    for h in hits:
                        row = db.execute("SELECT body FROM contents WHERE file_id=?", (h.data['id'],)).fetchone()
                        png = parser.call(h.data['path'], 1)
                        info = dict(name=h.data["name"], source=h.data["render_source"] or h.data["kind"],
                                    text=row[0][:200] if row else "",
                                    note=h.data["note"], preview=len(png))
                        if png:
                            library.VisualRanking().update(db, png, lambda: False)
                            similar, _ = library.search(db, visual=True)
                            info["similar"] = [(m.data["name"], m.page, round(m.score, 2)) for m in similar[:4]]
                        data["files"].append(info)
                finally:
                    parser.close()
            finally:
                db.close()
    except Exception:
        data["exception"] = traceback.format_exc()
    try:
        report.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return 2
    return int("exception" in data)
