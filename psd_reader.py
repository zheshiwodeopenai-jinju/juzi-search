"""Read PSD artwork and live type without opening or modifying it in Photoshop."""

import os
from io import BytesIO
from typing import Callable

from PIL import Image
from psd_tools import PSDImage
from psd_tools.api.pil_io import post_process
from psd_tools.compression import rle_impl
from psd_tools.constants import ColorMode, Compression, Resource
from psd_tools.psd import PSD
from psd_tools.psd.bin_utils import bounded_reader, read_be_array, read_fmt
from psd_tools.psd.header import FileHeader
from psd_tools.psd.image_resources import ImageResources
from psd_tools.psd.layer_and_mask import (
    ChannelDataList, ChannelImageData, LayerAndMaskInformation, LayerInfo, LayerRecords,
)

_EDGE = 3072
_STREAM_FILE = 128 << 20
_STREAM_PIXELS = 12_000_000
_MAX_FILE_IN_MEMORY = 384 << 20
_ALLOC = 640 << 20
_MODES = {ColorMode.GRAYSCALE: "L", ColorMode.RGB: "RGB", ColorMode.CMYK: "CMYK"}


def _fit(size):
    scale = min(1.0, _EDGE / max(size))
    return tuple(max(1, round(s * scale)) for s in size)


def _png(image):
    if max(image.size) > _EDGE:
        image = image.resize(_fit(image.size), Image.Resampling.LANCZOS, reducing_gap=3)
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if image.has_transparency_data else "RGB")
    buf = BytesIO()
    image.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def _read_plane(fp, width, height, depth, counts):
    """Decode horizontal strips, retaining at most one downsampled plane."""
    out_w, out_h = _fit((width, height))
    plane = Image.new("L", (out_w, out_h))
    row_bytes = width * (depth // 8)
    step = max(1, (4 << 20) * out_h // (row_bytes * height))
    for dest in range(0, out_h, step):
        end = min(dest + step, out_h)
        y0, y1 = dest * height // out_h, end * height // out_h
        if counts is None:
            data = fp.read((y1 - y0) * row_bytes)
        else:
            data = b"".join(rle_impl.decode(fp.read(counts[y]), row_bytes)
                            for y in range(y0, y1))
        if depth == 16:
            data = data[::2]  # The high byte of each big-endian sample.
        strip = Image.frombytes("L", (width, y1 - y0), data)
        plane.paste(strip.resize((out_w, end - dest), Image.Resampling.BOX), (0, dest))
    return plane


def _layer_info(fp, end):
    """Read the layer table, also checking Photoshop's 16-bit layer block."""
    length = read_fmt("I", fp)[0]
    if not length and fp.tell() + 4 <= end:
        mask = read_fmt("4s", fp)[0]
        if mask in (b"8BIM", b"8B64"):
            fp.seek(-4, os.SEEK_CUR)
        else:
            fp.seek(int.from_bytes(mask, "big"), os.SEEK_CUR)
        while fp.tell() + 12 <= end:
            signature, key, length = read_fmt("4s4sI", fp)
            if signature not in (b"8BIM", b"8B64"):
                raise ValueError("PSD 图层标识错误")
            if key in (b"Lr16", b"Layr"):
                break
            fp.seek((length + 3) & ~3, os.SEEK_CUR)
        else:
            return LayerInfo()
    if not length:
        return LayerInfo()
    with bounded_reader(fp, min(end - fp.tell(), length)) as table:
        count = read_fmt("h", table)[0]
        records = LayerRecords.read(table, count)
    empty = ChannelImageData([ChannelDataList() for _ in records])
    return LayerInfo(count, records, empty)


def _stream_merged(fp, header, notes):
    """Skip compressed layer pixels and decode the real merged canvas from disk.

    A layered print design can contain GBs of layer data. Keep just the layer
    records for type / artboard lookup and jump straight to the composite.
    """
    fp.seek(read_fmt("I", fp)[0], os.SEEK_CUR)  # Color mode data.
    if read_fmt("I", fp)[0] > 64 << 20:
        raise ValueError("PSD 图像资源过大")
    fp.seek(-4, os.SEEK_CUR)
    resources = ImageResources.read(fp)
    section_size = read_fmt("I", fp)[0]
    section_end = fp.tell() + section_size
    info = LayerInfo()
    if section_size:
        try:
            info = _layer_info(fp, section_end)
        except Exception:
            notes.append("PSD 图层信息无法完整读取")
    fp.seek(section_end)
    psd = PSDImage(PSD(header=header, image_resources=resources,
                       layer_and_mask_information=LayerAndMaskInformation(info)))
    if not psd.has_preview():
        return psd, None
    compression = read_fmt("H", fp)[0]
    if compression not in (Compression.RAW, Compression.RLE):
        return psd, None
    mode = _MODES[header.color_mode]
    w, h = header.width, header.height
    counts = (read_be_array("H", h * header.channels, fp)
              if compression == Compression.RLE else None)
    # Photoshop has already matted the merged color channels onto white.
    bands = [_read_plane(fp, w, h, header.depth, counts[n*h:(n+1)*h] if counts else None)
             for n in range(len(mode))]
    merged = Image.merge(mode, bands)
    return psd, post_process(merged, None, resources.get_data(Resource.ICC_PROFILE))


def _flatten(psd, notes):
    """Compatibility mode was off. Prefer full blending, then cached layer pixels."""
    notes.append("PSD 无可用合成图，已从可见图层重建，效果可能有差异")
    if not len(psd):
        notes[-1] = "PSD 无可用合成图或图层，请开启“最大兼容性”重新保存"
        return None
    if psd.width * psd.height < 6_000_000:
        try:
            return psd.composite(ignore_preview=True)
        except Exception:
            pass  # Some effects require optional vector / scientific libraries.
    canvas = Image.new("RGBA", _fit(psd.size))
    sx, sy = canvas.width / psd.width, canvas.height / psd.height
    rendered = 0
    for layer in psd.descendants():
        if layer.is_group() or not layer.is_visible() or not layer.opacity:
            continue
        try:
            image = layer.topil()
            if image is None:
                continue
            size = (max(1, round(image.width * sx)), max(1, round(image.height * sy)))
            image = image.resize(size, Image.Resampling.BILINEAR).convert("RGBA")
            if layer.opacity < 255:
                image.putalpha(image.getchannel("A").point(lambda a: a * layer.opacity / 255))
            canvas.alpha_composite(image, (round(layer.left * sx), round(layer.top * sy)))
            rendered += 1
        except Exception:
            continue
    if not rendered:
        notes[-1] = "PSD 无可用合成图，请开启“最大兼容性”重新保存"
        return None
    return canvas


def _open(fp, notes):
    header = FileHeader.read(fp)
    pixels = header.width * header.height
    size = os.fstat(fp.fileno()).st_size
    if size > _STREAM_FILE or pixels > _STREAM_PIXELS:
        if header.version == 1 and header.depth in (8, 16) and header.color_mode in _MODES:
            psd, image = _stream_merged(fp, header, notes)
            if image is not None:
                return psd, image
            if size > _MAX_FILE_IN_MEMORY:
                notes.append("PSD 过大且无可分段读取的合成图，请开启“最大兼容性”重新保存")
                return psd, None
        elif size > _MAX_FILE_IN_MEMORY:
            raise ValueError("PSD 尺寸或文件过大")
    fp.seek(0)
    psd = PSDImage.open(fp, max_alloc_bytes=_ALLOC)
    if psd.has_preview():
        try:
            image = psd.topil()
            if image is not None:
                return psd, image
        except Exception:
            pass
    return psd, _flatten(psd, notes)


def _text(group, notes):
    lines = []
    for layer in group.descendants():
        if layer.kind == "type" and layer.is_visible() and layer.opacity:
            try:
                value = "\n".join(layer.text.splitlines()).strip()
            except Exception:
                notes.append("部分 PSD 文字图层无法读取")
                continue
            if value:
                lines.append(value)
    return "\n".join(lines)


def read_psd(path, full_sink: Callable[[int, bytes], None], target=0):
    """Page one is the whole artwork. Further pages show individual artboards."""
    notes, pages = [], []
    try:
        with open(path, "rb") as fp:
            psd, image = _open(fp, notes)
    except Exception:
        return [], "无法读取 PSD，请检查文件完整性或开启“最大兼容性”重新保存"

    parts = [(psd, None)]
    for layer in psd.descendants():
        if layer.kind == "artboard" and layer.is_visible():
            try:
                l, t, r, b = layer.bbox
                rect = (max(0, l), max(0, t), min(psd.width, r), min(psd.height, b))
                if rect[0] < rect[2] and rect[1] < rect[3] and rect != (0, 0, *psd.size):
                    parts.append((layer, rect))
            except ValueError:
                notes.append("PSD 画板位置无法读取")

    for number, (group, box) in enumerate(parts, 1):
        if target and target != number:
            continue
        pages.append((number, _text(group, notes)))
        if image is not None:
            if box:
                sx, sy = image.width / psd.width, image.height / psd.height
                l, t, r, b = (round(a * scale) for a, scale in zip(box, (sx, sy, sx, sy)))
                if r <= l or b <= t:
                    notes.append("部分 PSD 画板过小")
                    continue
                full_sink(number, _png(image.crop((l, t, r, b))))
            else:
                full_sink(number, _png(image))
    if target and not pages:
        notes.append("未找到指定 PSD 画板")
    return pages, "；".join(dict.fromkeys(notes))
