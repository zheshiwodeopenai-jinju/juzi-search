"""Index whole canvases, artboards and individual designs with stable page numbers."""
import os
import tempfile
import shutil
import struct
import zipfile


def _with_local(path, read):
    if path.startswith("\\\\") and os.path.getsize(path) >= 1024 * 1024:
        with tempfile.TemporaryDirectory(prefix="jinju-art-", ignore_cleanup_errors=True) as tmp:
            local = os.path.join(tmp, "drawing" + os.path.splitext(path)[1].lower())
            with open(path, "rb") as source, open(local, "wb") as dest:
                shutil.copyfileobj(source, dest, length=2*1024*1024)
            return read(local)
    return read(path)


def extract(path, retain=None):
    return _with_local(path, lambda local: _extract_local(local, retain))


def _cdr_data(path):
    """Avoid launching an editor for an incomplete ZIP or a thumbnail alone."""
    with open(path, "rb") as raw:
        if raw.read(4) != b"PK\x03\x04":
            return True
    try:
        with zipfile.ZipFile(path) as z:
            return any(name.lower().endswith(("root.dat", "riffdata.cdr")) for name in z.namelist())
    except zipfile.BadZipFile:
        return False


def _read_design(path, sink, target=0):
    if path.lower().endswith(".psd"):
        from psd_reader import read_psd
        return (*read_psd(path, sink, target), "PSD")
    from ai_reader import read_ai, NO_PDF, is_placeholder
    rendered = False

    def store(number, png):
        nonlocal rendered
        sink(number, png)
        rendered = True

    pages, note = read_ai(path, store, target)
    if not rendered and note.startswith(("旧版 AI/EPS", NO_PDF, "未检测到兼容的 AI 画板")):
        from corel_reader import read_corel
        # Corel may import the same Illustrator compatibility notice as a page.
        # Verify its native text before indexing the fallback images.
        with tempfile.TemporaryDirectory(prefix="ai-import-", ignore_cleanup_errors=True) as tmp:
            fallback = {}
            def keep(number, png):
                output = os.path.join(tmp, f"{number}.png")
                with open(output, "wb") as stream:
                    stream.write(png)
                fallback[number] = output
            native, detail = read_corel(path, keep, target)
            if fallback and not any(is_placeholder(text) for _, text in native):
                for n in sorted(fallback):
                    with open(fallback[n], "rb") as stream:
                        sink(n, stream.read())
                return native or pages, detail, "CorelDRAW"
    return pages, note, "AI"


class PreviewSession:
    """Hold a single private drawing for page turns until selection changes or the reader idles."""
    def __init__(self):
        from contextlib import ExitStack
        self.stack = ExitStack()
        self.key = None
        self.reader = self.pages = None

    def close(self):
        self.key = None
        self.pages = self.reader = None
        self.stack.close()

    def _open(self, path, size):
        import cdr_reader as cdr
        from cdr_fast import preview_sources
        from pathlib import Path
        folder = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="design-view-", ignore_cleanup_errors=True)))
        if path.startswith("\\\\") and size >= 1024 * 1024:
            local = folder / "source.cdr"
            with open(path, "rb") as source, local.open("wb") as dest:
                shutil.copyfileobj(source, dest, length=2*1024*1024)
            path = str(local)
        self.local = path
        self.corel = not cdr.find_vdr()
        with open(path, "rb") as raw:
            self.damaged = raw.read(4)==b"PK\x03\x04" and not zipfile.is_zipfile(raw)
        if self.damaged or self.corel:
            return
        for source in preview_sources(path, folder):
            try:
                from contextlib import ExitStack
                with ExitStack() as trial:
                    reader, doc = trial.enter_context(cdr._document(str(source)))
                    pages = cdr._fit_pages(reader, doc, range(1, len(doc["pages"])+1))
                    self.stack.enter_context(trial.pop_all())
                    self.reader, self.pages = reader, pages
                    return
            except Exception:
                continue

    def get(self, path, page):
        try:
            stat = os.stat(path)
            key = (path,stat.st_size,stat.st_mtime_ns)
            if self.key != key:
                self.close()
                self._open(path, stat.st_size)
                self.key = key
            if self.reader and 1 <= page <= len(self.pages):
                return self.reader.png(self.pages[page-1], page, 3072)
            if self.corel and _cdr_data(self.local):
                from corel_reader import read_corel
                found = {}
                read_corel(self.local, found.__setitem__, target=page)
                return found.get(page, b"")
            if not self.reader and self.damaged:
                from cdr_embedded import read_embedded
                found = {}
                read_embedded(self.local, found.__setitem__, target=page)
                if page in found:
                    return found[page]
        except Exception:
            pass
        self.close()
        return b""


def preview(path, page):
    if path.lower().endswith((".ai", ".psd")):
        found = {}
        _with_local(path, lambda local: _read_design(local, found.__setitem__, page))
        return found.get(page, b"")
    session = PreviewSession()
    try:
        return session.get(path, page)
    finally:
        session.close()


def _extract_local(path, retain=None):
    from cdr_reader import read_cdr, find_vdr
    from pdf_reader import ocr_image
    import regions
    from visual import feature
    import cv2
    cv2.setNumThreads(1)
    full, extra, parts = {}, {}, []
    warnings = []
    mode = os.environ.get("JINJU_CDR_MODE", "full")
    large = os.stat(path).st_size >= 400_000_000

    def read_text(data, positions=None):
        try:
            return ocr_image(data, positions)
        except Exception:
            warnings.append("部分图像 OCR 失败")
            return ""

    def index(number, png):
        if number in full:
            return
        width, height = struct.unpack(">II", png[16:24])
        full[number] = feature(png)
        if retain:
            retain(number, png)
        found = extra.setdefault(number, [])
        positions = []
        found.append(read_text(png, positions))
        boxes = regions.split_artwork(png)
        for i, (box, piece) in enumerate(zip(boxes, regions.crop(png, boxes)), 1):
            x, y, x2, y2 = box
            bounds = [x / width, y / height, x2 / width, y2 / height]
            words = [s for cx,cy,s in positions if bounds[0] <= cx <= bounds[2] and bounds[1] <= cy <= bounds[3]]
            # Large lettering sometimes fills the crop and is only picked up on the full canvas.
            segment = "\n".join(dict.fromkeys(words + read_text(piece).splitlines()))
            parts.append((number, i, bounds, feature(piece), segment))
            if segment:
                found.append(segment)

    def alternate():
        from cdr_native import read_native
        return read_native(path, index)

    source = "VDR"
    pages, note = [], ""
    is_cdr = path.lower().endswith(".cdr")
    use_vdr = is_cdr and bool(find_vdr())
    if not is_cdr:
        pages, note, source = _read_design(path, index)
    elif not use_vdr:
        if _cdr_data(path):
            from corel_reader import read_corel
            pages, note = read_corel(path, index)
            source = "CorelDRAW"
        else:
            note = "CDR 缺少可读取的文档数据"
    elif large or mode == "native":
        try:
            pages, note = alternate()
            source = "VDR-large"
        except Exception as exc:
            note = "大图解析失败 " + str(exc)[:80]
    if use_vdr and not full and mode != "native" and (not large or os.stat(path).st_size < 800_000_000):
        source = "VDR"
        pages, note = read_cdr(path, full_sink=index)
    if use_vdr and not full and not large and mode != "native":
        try:
            backup, hint = alternate()
            if full:
                source = "VDR-large"
                pages, note = backup or pages, hint
        except Exception:
            pass
    if is_cdr and not full and not pages:
        with open(path, "rb") as raw:
            damaged = raw.read(4) == b"PK\x03\x04" and not zipfile.is_zipfile(raw)
        if damaged:
            from cdr_embedded import read_embedded
            def embedded(index, data):
                full[index] = feature(data)
                if retain:
                    retain(index, data)
                extra[index] = [read_text(data)]
            try:
                read_embedded(path, embedded)
            except Exception:
                warnings.append("部分内嵌图无法读取")
            if full:
                source = "embedded"
                note = "文件缺损，仅收录内嵌图，无法恢复排版"
            else:
                note = "文件缺损，缺少页面布局"
    if not full:
        source = "text-only" if any(s.strip() for _, s in pages) else "failed"
        note = "未获得完整画布，需检查" + (" · "+note if note else "")
    grouped = {n: [text] for n, text in pages}
    for number, strings in extra.items():
        lines = grouped.setdefault(number, [])
        known = {"".join(x.split()) for text in lines for x in text.splitlines()}
        for string in strings:
            for line in string.splitlines():
                clean = "".join(line.split())
                if clean and clean not in known:
                    known.add(clean)
                    lines.append(line)
    merged = [(n, "\n".join(raw)) for n,raw in sorted(grouped.items()) if raw]
    if not merged and full:
        warnings.append("内嵌图未识别到文字" if source=="embedded" else "全画布已收录，未识别到文字")
    notes = list(dict.fromkeys(m for m in (note, *warnings) if m))
    return merged, " · ".join(notes), sorted(full.items()), dict(source=source, parts=parts)
