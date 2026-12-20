"""Read PDFs and recognise rendered artwork locally, without writing to the source."""

from functools import cache
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from typing import Callable

import pymupdf


def ocr_available() -> bool:
    """A cheap installation check. Load the ONNX sessions only in the scan worker."""
    spec = find_spec("rapidocr_onnxruntime")
    if not spec or not spec.origin or not all(find_spec(m) for m in ("onnxruntime", "cv2", "PIL")):
        return False
    folder = Path(spec.origin).parent
    return (folder / "config.yaml").is_file() and len(list((folder / "models").glob("*.onnx"))) >= 3


@cache
def _engine():
    try:
        import cv2
        from rapidocr_onnxruntime import RapidOCR, utils
        cv2.setNumThreads(1)
        # RapidOCR 1.2 creates three unrestricted ONNX pools per parser.
        # Limit only our private instances while the constructor is running.
        make_options = utils.SessionOptions
        def local_options():
            options = make_options()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            return options

        # Bounding the longest side also works for panoramic banners. The default
        # scales the shortest side up, which can exhaust memory on those files.
        utils.SessionOptions = local_options
        try:
            return RapidOCR(det_model_path=None, det_limit_type="max",
                            det_limit_side_len=1440, width_height_ratio=-1)
        finally:
            utils.SessionOptions = make_options
    except Exception as exc:
        raise RuntimeError("本机 OCR 引擎或模型无法加载") from exc


def ocr_image(png_bytes: bytes, positions=None) -> str:
    """Recognise an in-memory image, including transparent CDR previews."""
    engine = _engine()
    try:
        import numpy as np
        from PIL import Image

        with Image.open(BytesIO(png_bytes)) as image:
            if image.width * image.height > 32_000_000:
                raise RuntimeError("图片过大，已跳过 OCR")
            image.thumbnail((2048, 2048))
            if "A" in image.getbands() or "transparency" in image.info:
                rgba = image.convert("RGBA")
                rgb = Image.new("RGB", image.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
            else:
                rgb = image.convert("RGB")
            # Many CDR previews are only 256 px. Upscale before text detection.
            if max(rgb.size) < 768:
                ratio = min(3, 768 / max(rgb.size))
                rgb = rgb.resize(tuple(round(d * ratio) for d in rgb.size), Image.Resampling.LANCZOS)
            rows, _ = engine(np.asarray(rgb))
            if positions is not None:
                for box, text, *_ in rows or []:
                    if text.strip() and box:
                        positions.append((sum(p[0] for p in box)/len(box)/rgb.width,
                                          sum(p[1] for p in box)/len(box)/rgb.height, text.strip()))
            return "\n".join(row[1].strip() for row in rows or [] if row[1].strip())
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("图片解码或 OCR 识别失败") from exc


def _mixed_artwork(page: pymupdf.Page, text: str) -> bool:
    """Check for a scan with a short caption, or outlined text and a page number."""
    if len("".join(text.split())) > 100:
        return False
    area = page.rect.get_area()
    paths = 0
    for kind, bounds in page.get_bboxlog():
        if kind == "fill-image" and pymupdf.Rect(bounds).get_area() >= area * 0.20:
            return True
        if kind in ("fill-path", "stroke-path"):
            paths += 1
            if paths >= 8:
                return True
    return False


def _render(page: pymupdf.Page, edge: int) -> bytes:
    scale = min(4.0, edge / max(page.rect.width, page.rect.height))
    return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")


def read_pdf(path: str, ocr: Callable[[bytes], str] | None = None,
             image_sink: Callable[[int, bytes], None] | None = None,
             retain_preview=False) -> tuple[list[tuple[int, str]], str]:
    """Extract text and optionally stream a PNG for each nonempty, one-based page."""
    pages = []
    warnings = []
    try:
        doc = pymupdf.open(path)
    except PermissionError:
        return [], "文件被占用或没有读取权限"
    except Exception:
        return [], "无法打开 PDF，文件可能损坏或尚未复制完成"

    with doc:
        if not doc.is_pdf:
            return [], "文件内容不是 PDF"
        if doc.needs_pass:
            return [], "PDF 受密码保护"
        flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
        for number in range(1, doc.page_count + 1):
            try:
                page = doc[number - 1]
            except Exception:
                warnings.append(f"第 {number} 页无法读取")
                continue
            try:
                raw = page.get_text("text", sort=True, flags=flags)
                # Duplex scans and print layouts can include intentional blanks.
                if not raw.strip() and not page.get_contents() and not page.first_annot:
                    continue
            except Exception:
                raw = "\ufffd"  # Still try the rendered page if its text layer is invalid.
            invalid = "\ufffd" in raw or any("\ue000" <= char <= "\uf8ff" for char in raw)
            text = raw.replace("\ufffd", " ").replace("\x00", "").strip()
            needs_ocr = not text or invalid
            if ocr is not None and not needs_ocr:
                try:
                    needs_ocr = _mixed_artwork(page, text)
                except Exception:
                    needs_ocr = True
            recognise = ocr is not None and needs_ocr
            if recognise or image_sink is not None:
                try:
                    png = _render(page, 1920 if recognise or retain_preview else 720)
                except Exception:
                    png = None
                    warnings.append(f"第 {number} 页渲染失败")
                # A recognition error must not prevent image search, and vice versa.
                if png and image_sink is not None:
                    try:
                        image_sink(number, png)
                    except Exception:
                        warnings.append(f"第 {number} 页图像索引失败")
                if png and recognise:
                    try:
                        extra = ocr(png).strip()
                        if extra and "".join(extra.split()) not in "".join(text.split()):
                            text = (text + "\n" + extra).strip()
                        elif not text:
                            warnings.append(f"第 {number} 页未识别到文字")
                    except Exception as exc:
                        reason = str(exc) if isinstance(exc, RuntimeError) else "图片识别失败"
                        warnings.append(f"第 {number} 页{reason[:36]}")
            if needs_ocr and ocr is None:
                warnings.append(f"第 {number} 页文字无法完整提取，可开启 OCR")
            if text:
                pages.append((number, text))

    if not warnings:
        return pages, "" if pages else "PDF 没有可检索的文字"
    summary = warnings[0]
    if len(warnings) > 1:
        summary += f"（共 {len(warnings)} 项提示）"
    return pages, summary
