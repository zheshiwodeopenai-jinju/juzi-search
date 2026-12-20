"""Read complete PDF-compatible Illustrator artboards and legacy AI text locally."""

import re
import struct
import unicodedata
from pathlib import Path
from typing import Callable

import pymupdf


NO_PDF = "AI 未包含 PDF 兼容画面，请在 Illustrator 另存时勾选“创建 PDF 兼容文件”"
_DOS_EPS = b"\xc5\xd0\xd3\xc6"


def is_placeholder(text: str) -> bool:
    """Illustrator can save a PDF wrapper whose only page is an instructions sheet."""
    compact = re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())
    if "illustrator" not in compact:
        return False
    return ("withoutpdfcontent" in compact or
            "createpdfcompatiblefile" in compact and "illustratornativeformatoptions" in compact or
            bool(re.search(r"(?:没有|沒有|不|未|無|无)(?:包含|含|包括|儲存|存储)?pdf(?:内容|內容)", compact)))


_TEXT_OP = re.compile(rb"(?:\(((?:\\.|[^()\\])*)\)|<([0-9A-Fa-f ]+)>)\s*(?:Tx|TX|Tj|show)\b")
_ESCAPE = re.compile(rb"\\([0-7]{1,3}|.)")
_SPECIAL = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


def _unescape(match):
    value = match[1]
    if value[:1] in b"01234567":
        return bytes([int(value, 8) & 255])
    return _SPECIAL.get(value, value)


def _decode(match):
    if match[1] is not None:
        data = _ESCAPE.sub(_unescape, match[1])
    else:
        try:
            data = bytes.fromhex(match[2].decode("ascii"))
        except ValueError:
            return ""
    if data.startswith((b"\xfe\xff", b"\xff\xfe")):
        return data.decode("utf-16", "ignore").strip()
    for encoding in ("utf-8", "gb18030", "cp1252"):
        try:
            return data.decode(encoding).replace("\x00", "").strip()
        except UnicodeDecodeError:
            pass
    return ""


def _legacy(source, header, target):
    # Never execute PostScript or treat the embedded TIFF/WMF preview as artwork.
    start, size = 0, source.seek(0, 2)
    if header.startswith(_DOS_EPS):
        if len(header) < 12:
            return [], "旧版 AI/EPS 文件头不完整"
        start, length = struct.unpack_from("<II", header, 4)
        if start < 12 or start + length > size:
            return [], "旧版 AI/EPS 数据不完整"
        size = start + length
    source.seek(start)
    remaining = size - start
    pages, skip, number = {}, [], 0
    while remaining:
        # Limit a single read even for files with large inline rasters.
        chunk = source.readline(min(65536, remaining))
        if not chunk:
            break
        remaining -= len(chunk)
        for line in chunk.splitlines():
            line = line.strip()
            match = re.match(rb"%%Begin(Document|Prolog|Resource|Data|Binary|Preview)\b", line)
            if match:
                skip.append(b"%%End" + match[1])
            if skip:
                if line.startswith(skip[-1]):
                    skip.pop()
                continue
            if line == b"%%EOF":
                remaining = 0
                break
            if line.startswith(b"%%Page:"):
                number += 1
            if line.startswith(b"%") or (target and target != (number or 1)):
                continue
            if b")" not in line and b">" not in line:
                continue
            for match in _TEXT_OP.finditer(line):
                text = _decode(match)
                if text:
                    pages.setdefault(number or 1, []).append(text)
    result = [(n, "\n".join(lines)) for n, lines in pages.items()]
    if any(is_placeholder(text) for _, text in result):
        return [], NO_PDF
    status = "仅提取部分文字，未读取画面" if result else "未能读取画面和文字"
    return result, f"旧版 AI/EPS {status}，可另存为 PDF 兼容 AI"


def _artboards(doc, full_sink, target):
    if not doc.is_pdf:
        return [], "未检测到 AI 的 PDF 兼容画面"
    if doc.needs_pass:
        return [], "AI 画板受密码保护"
    if target < 0 or target > doc.page_count:
        return [], f"AI 没有第 {target} 个画板"
    pages, warnings, found = [], [], False
    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    for number in ([target] if target else range(1, doc.page_count + 1)):
        try:
            page = doc[number - 1]
        except Exception:
            warnings.append(f"第 {number} 个画板无法打开")
            continue
        try:
            text = page.get_text("text", sort=True, flags=flags).strip()
            if is_placeholder(text):
                warnings.append(NO_PDF)
                continue
            if not text and not page.get_contents() and not page.first_annot:
                continue
            text = text.replace("\ufffd", " ").replace("\x00", "").strip()
            if text:
                pages.append((number, text))
        except Exception:
            warnings.append(f"第 {number} 个画板原生文字读取失败")
        try:
            scale = 3072 / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            png = pix.tobytes("png")
            del pix
        except Exception:
            warnings.append(f"第 {number} 个画板渲染失败")
            continue
        try:
            full_sink(number, png)
            found = True
        except Exception:
            warnings.append(f"第 {number} 个画板图像索引失败")
    if warnings:
        return pages, warnings[0] + (f"（共 {len(warnings)} 项提示）" if len(warnings) > 1 else "")
    return pages, "" if found else "AI 没有可读取的画板内容"


def read_ai(path: str | Path, full_sink: Callable[[int, bytes], None],
            target: int = 0) -> tuple[list[tuple[int, str]], str]:
    """Stream each nonempty artboard as PNG. Positive targets select a single artboard."""
    try:
        with open(path, "rb") as source:
            header = source.read(1024)
            if header.startswith((_DOS_EPS, b"%!PS")):
                return _legacy(source, header, target)
            if b"%PDF-" not in header:
                return [], "未检测到兼容的 AI 画板，文件可能不完整或未启用 PDF 兼容"
        with pymupdf.open(str(path), filetype="pdf") as doc:
            return _artboards(doc, full_sink, target)
    except PermissionError:
        return [], "文件被占用或没有读取权限"
    except Exception:
        return [], "无法打开 AI，文件可能损坏或尚未复制完成"
