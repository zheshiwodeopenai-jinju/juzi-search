"""Read CDRs with a private, headless Vectra Draw process. Never save the drawing."""

import atexit
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import zipfile
from contextlib import contextmanager, suppress
from io import BytesIO
from pathlib import Path
from typing import Callable

_MB = 1024 * 1024
_lock = threading.RLock()
_session = None


def find_vdr() -> str | None:
    """Use the user's configured VDR. Never discover executables in a drawing directory."""
    override = os.environ.get("VDR_EXE", "").strip().strip('"')
    if not override:
        return None
    path = Path(override)
    return str(path) if path.is_absolute() and path.is_file() else None


def _windows_job(process):
    """Bound the native reader's memory and stop it even on an abrupt worker exit."""
    if os.name == "nt":
        try:
            import win32api
            import win32job as job

            group = job.CreateJobObject(None, "")
            kind = job.JobObjectExtendedLimitInformation
            info = job.QueryInformationJobObject(group, kind)
            info["BasicLimitInformation"]["LimitFlags"] = (
                job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | job.JOB_OBJECT_LIMIT_PROCESS_MEMORY)
            available = win32api.GlobalMemoryStatusEx()["AvailPhys"]
            info["ProcessMemoryLimit"] = min(8 * 1024 * _MB, max(2 * 1024 * _MB, available // 6))
            job.SetInformationJobObject(group, kind, info)
            handle = win32api.OpenProcess(0x0101, False, process.pid)  # SET_QUOTA | TERMINATE
            job.AssignProcessToJobObject(group, handle)
            return group
        except Exception:
            pass  # Pipe EOF also closes VDR on hosts without job support.


class _Reader:
    def __init__(self, exe):
        self.folder = tempfile.TemporaryDirectory(prefix="cdr-read-", ignore_cleanup_errors=True)
        root = self.folder.name
        env = dict(os.environ, TRACEDRAW_CONFIG_DIR=root, TRACEDRAW_WRITE_ROOTS=root,
                   TMP=root, TEMP=root)
        self.process = subprocess.Popen(
            [exe, "--mcp"], cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.job = _windows_job(self.process)
        self.idle = None
        self.serial = self.files = self.bytes = 0

    def close(self):
        if self.idle:
            self.idle.cancel()
        p = self.process
        with suppress(OSError):
            p.stdin.close()
        try:
            p.wait(timeout=1)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        p.stdout.close()
        self.job = None
        self.folder.cleanup()

    def call(self, name, **args):
        self.serial += 1
        request = dict(jsonrpc="2.0", id=self.serial, method="tools/call",
                       params=dict(name=name, arguments=args))
        p = self.process
        timeout = threading.Timer(240 if name in ("open","run_commands") else 90, p.kill)
        timeout.daemon = True
        timeout.start()
        try:
            p.stdin.write(json.dumps(request).encode() + b"\n")
            p.stdin.flush()
            line = p.stdout.readline(32 * _MB)
        finally:
            timeout.cancel()
        if not line.endswith(b"\n"):
            p.kill()
            raise OSError("VDR closed or response exceeded 32 MiB")
        reply = json.loads(line)
        result = reply.get("result", {})
        if reply.get("id") != self.serial or result.get("isError") or not result.get("content"):
            raise ValueError("VDR could not read this object or file")
        if name not in ("export", "run_commands"):
            return json.loads(result["content"][0]["text"])

    def png(self, page, number, edge):
        size = page["size_mm"]
        longest = max(size["width"], size["height"])
        if not 0 < longest <= 25.4 * 4000:
            raise ValueError("Unsupported page dimensions")
        path = Path(self.folder.name) / f"page-{self.serial}.png"
        try:
            self.call("export", path=str(path), page_index=number - 1,
                      dpi=min(1200, edge * 25.4 / longest))
            return path.read_bytes()
        finally:
            path.unlink(missing_ok=True)


def close_vdr():
    global _session
    with _lock:
        if _session:
            old, _session = _session, None
            old.close()


atexit.register(close_vdr)


@contextmanager
def _document(path):
    # VDR retains open documents. Reuse it only for short batches of small files.
    global _session
    size = Path(path).stat().st_size
    with _lock:
        if _session and (_session.process.poll() is not None or _session.bytes + size > 64 * _MB):
            close_vdr()
        if not _session:
            exe = find_vdr()
            if not exe:
                raise FileNotFoundError("VDR")
            _session = _Reader(exe)
        reader = _session
        if reader.idle:
            reader.idle.cancel()
        reader.files += 1
        reader.bytes += size
        try:
            path = os.path.abspath(path)
            if _MB <= size <= 300 * _MB and not path.startswith("\\\\"):
                from cdr_curves import render_source
                with render_source(path) as source:
                    doc = reader.call("open", path=source)
            else:
                doc = reader.call("open", path=path)
            if not doc.get("pages"):
                raise ValueError("No pages")
            yield reader, doc
        except Exception:
            close_vdr()
            raise
        else:
            if reader.files >= 24 or reader.bytes >= 64 * _MB or reader.process.poll() is not None:
                close_vdr()
            else:
                def close_idle():
                    with _lock:
                        if reader is _session and reader.idle is threading.current_thread():
                            close_vdr()

                reader.idle = threading.Timer(8, close_idle)
                reader.idle.daemon = True
                reader.idle.start()


def _previews(path, number=None, edge=1920):
    """Stream embedded CDR page previews. A generic cover belongs to page 1 only."""
    try:
        from PIL import Image

        with zipfile.ZipFile(path) as archive:
            candidates = {}
            for info in archive.infolist():
                if not 0 < info.file_size <= 16 * _MB:
                    continue
                member = Path(info.filename)
                # Modern documents also carry binary content/data/page1.dat.
                if member.suffix.lower() not in (".png", ".bmp", ".jpg", ".jpeg"):
                    continue
                stem = member.stem.lower()
                match = re.fullmatch(r"page[ _-]*0*([1-9]\d{0,5})", stem)
                if not match and stem not in {"preview", "thumbnail", "thumb"}:
                    continue
                index = int(match[1]) if match else 1
                if number is None or index == number:
                    candidates.setdefault(index, []).append(info)
            for index in sorted(candidates):
                for info in sorted(candidates[index], key=lambda i: -i.file_size):
                    try:
                        with Image.open(BytesIO(archive.read(info)), formats=("PNG", "JPEG", "BMP")) as img:
                            if img.width * img.height > 32_000_000:
                                continue
                            img.thumbnail((edge, edge))
                            data = BytesIO()
                            img.convert("RGBA").save(data, "PNG")
                    except Exception:
                        continue
                    yield index, data.getvalue()
                    break
    except Exception:
        pass


def _preview(path, number, edge=1920):
    return next(_previews(path, number, edge), (number, b""))[1]


def _visible(page):
    # Work with top-level objects. A group already includes its children's transforms.
    return [obj for layer in page.get("layers", []) if layer.get("visible", True)
            for obj in layer.get("objects", [])
            if obj.get("visible", True) and obj.get("opacity", 1) > 0]


def _frame(page):
    """Fit the entire design, including artwork outside the print sheet, with a small bleed."""
    objects = _visible(page)
    if not objects or not page.get("size_mm"):
        return []
    left = bottom = math.inf
    right = top = -math.inf
    for obj in objects:
        b = obj["bounds_mm"]
        stroke = (obj.get("outline") or {}).get("width_mm", 0) / 2
        left = min(left, b["x0"] - stroke)
        bottom = min(bottom, b["y0"] - stroke)
        right = max(right, b["x1"] + stroke)
        top = max(top, b["y1"] + stroke)
    width, height = right - left, top - bottom
    extent = max(width, height)
    if not math.isfinite(extent) or extent <= 0:
        return []
    sheet = page["size_mm"]
    # Leave intentional page margins in place if the artwork already fits and occupies the page.
    if (left >= 0 and bottom >= 0 and right <= sheet["width"] and top <= sheet["height"]
            and extent >= .65 * max(sheet.values()) and extent <= 10_000):
        return []
    # VDR clamps PNG exports to at least 1 dpi. Scale extremely large signs on the
    # in-memory copy so the exported bitmap still respects the requested pixel budget.
    scale = min(1, 10_000 / extent)
    margin = max(.009 * extent, .01)
    return [
        dict(cmd="resize_page", page=page["id"],
             size=dict(width=(width + 2 * margin) * scale, height=(height + 2 * margin) * scale)),
        dict(cmd="transform_shapes", shapes=[obj["id"] for obj in objects],
             transform=[scale, 0, 0, scale, (margin - left) * scale, (margin - bottom) * scale]),
    ]


def _fit_pages(reader, doc, numbers):
    """Apply all changes to the private in-memory drawing in a single VDR operation."""
    commands = []
    pages = list(doc["pages"])
    for n in numbers:
        page = pages[n - 1]
        changes = _frame(page)
        if changes:
            pages[n - 1] = dict(page, size_mm=changes[0]["size"])
            commands.extend(changes)
    if commands:
        reader.call("run_commands", commands=commands, expected_revision=doc["revision"],
                    expected_document_token=doc["document_token"])
    return pages


FONT_NOTE = "已读整幅，部分嵌入字体无法载入"
SHEET_NOTE = "原纸张尺寸异常，已按图形范围展开"
OBJECT_NOTE = "VDR 提示部分对象可能未完整读取"


def warning_type(doc):
    problems = doc.get("import_warnings", [])
    if not problems:
        return ""
    remaining = [str(reason).lower() for reason in problems if "font" not in str(reason).lower()]
    if not remaining:
        return FONT_NOTE
    if all("page size" in s for s in remaining):
        return SHEET_NOTE + ("，部分字体无法载入" if len(problems)>len(remaining) else "")
    return OBJECT_NOTE


def render_cdr(path: str, page: int = 1, *, full_only=False) -> bytes:
    """Render all visible artwork on the requested page, including off-sheet layouts."""
    if page < 1:
        return b""
    try:
        with _document(path) as (reader, doc):
            pages = _fit_pages(reader, doc, [page])
            return reader.png(pages[page - 1], page, 3072 if full_only else 2200)
    except Exception:
        return b"" if full_only else _preview(path, page)


def _read_page(reader, page):
    """Text is present on group children. Clipping frames and tables need object_state."""
    lines = []
    artwork = False
    curves = 0
    stack = [o for layer in page["layers"] for o in layer["objects"]][::-1]
    while stack:
        obj = stack.pop()
        if obj.get("type") in ("clip_frame", "table"):
            try:
                obj = reader.call("object_state", id=obj["id"])["object"]
            except (OSError, ValueError, KeyError):
                artwork = True
                continue
        kind = obj.get("kind", obj)
        typ = kind.get("type")
        if typ == "group":
            stack.extend(reversed(kind["children"]))
        elif typ == "clipframe":
            stack.extend(reversed(kind["contents"]))
            stack.append(kind["frame"])
        elif typ == "text":
            lines.append(kind.get("text") or "".join(s["text"] for s in kind.get("spans", [])))
        elif typ == "table":
            lines.extend("".join(s["text"] for s in c["text"]) for c in kind["cells"])
        elif typ in ("symbol", "symbolinstance", "bitmap"):
            artwork = True
        elif typ in ("curve", "path"):
            curves += 1
    raw = "\n".join(lines)
    text = raw.replace("\ufffd", " ").replace("\x00", "").strip()
    return text, not text or "\ufffd" in raw or artwork or curves >= 5


def _process_image(number, png, text, ocr, image_sink, warnings):
    if image_sink is not None:
        try:
            image_sink(number, png)
        except Exception:
            warnings.append(f"第 {number} 页图像索引失败")
    if ocr is not None:
        try:
            extra = ocr(png).strip()
            if extra and "".join(extra.split()) not in "".join(text.split()):
                text = (text + "\n" + extra).strip()
            if not text:
                warnings.append(f"第 {number} 页未识别到文字")
        except Exception:
            warnings.append(f"第 {number} 页图片识别失败")
    return text


def read_cdr(path: str, ocr: Callable[[bytes], str] | None = None,
             image_sink: Callable[[int, bytes], None] | None = None,
             full_sink: Callable[[int, bytes], None] | None = None) -> tuple[list[tuple[int, str]], str]:
    """Stream full VDR renders to full_sink. Only image_sink accepts embedded thumbnails."""
    pages, warnings = [], []
    opened = False
    full_pages = 0
    try:
        with _document(path) as (reader, doc):
            opened = True
            drawing = doc["pages"]
            fitted = True
            if ocr is not None or image_sink is not None or full_sink is not None:
                try:
                    drawing = _fit_pages(reader, doc, range(1, len(drawing) + 1))
                except Exception:
                    fitted = False
                    warnings.append("VDR 无法展开完整画幅")
            for number, page in enumerate(drawing, 1):
                if not any(layer.get("objects") for layer in page.get("layers", [])):
                    continue
                try:
                    text, artwork = _read_page(reader, page)
                except Exception:
                    text, artwork = "", True
                    warnings.append(f"第 {number} 页原生文字读取失败")
                recognise = ocr if artwork else None
                visible = _visible(page)
                full = full_sink is not None and fitted and bool(visible)
                if full or recognise is not None or image_sink is not None:
                    if full:
                        edge = 3072 if len(visible) >= 6 or artwork else 2304
                    else:
                        edge = 1920 if recognise is not None else 720
                    try:
                        png = reader.png(page, number, edge)
                    except Exception:
                        png = _preview(path, number, edge) if recognise or image_sink else b""
                        warnings.append(f"第 {number} 页渲染失败" + ("，使用内嵌预览" if png else ""))
                    else:
                        if full:
                            try:
                                full_sink(number, png)
                                full_pages += 1
                            except Exception:
                                warnings.append(f"第 {number} 页全幅图像识别失败")
                    if png:
                        text = _process_image(number, png, text, recognise, image_sink, warnings)
                if not text and ocr is None and full_sink is None:
                    warnings.append(f"第 {number} 页无可编辑文字，可开启 OCR")
                if text:
                    pages.append((number, text))
            if doc.get("import_warnings"):
                warnings.append(warning_type(doc) if full_pages else OBJECT_NOTE)
    except Exception:
        reason = "VDR 无法完整读取 CDR" if find_vdr() else "未找到 Vectra Draw"
        if not opened and (ocr is not None or image_sink is not None):
            for number, png in _previews(path, edge=1920 if ocr is not None else 720):
                if text := _process_image(number, png, "", ocr, image_sink, warnings):
                    pages.append((number, text))
                opened = True
            if opened:
                reason += "，仅识别内嵌预览"
                if warnings:
                    reason += "，" + warnings[0]
        return pages, reason
    if not warnings:
        return pages, "" if pages or full_pages else "CDR 没有可检索的文字"
    return pages, warnings[0] + (f"（共 {len(warnings)} 项提示）" if len(warnings) > 1 else "")
