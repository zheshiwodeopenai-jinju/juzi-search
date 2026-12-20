"""Compact, offline image retrieval for artwork, page renders and screenshots."""

from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps


# Each record has a whole-page view and one with a uniform frame removed.
# Quantised orientations, edge layout, perceptual DCT hash, colour and aspect.
_MAGIC = b"VS01"
_HOG = 8 * 8 * 6
_EDGES = _HOG + 16 * 16
_DCT = _EDGES + 12 * 12
_COLOR = _DCT + 8 * 8 * 3
_WIDTH = _COLOR + 1
_SIZE = len(_MAGIC) + 2 * _WIDTH


def _decode(data):
    try:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 64_000_000:
                raise ValueError("图片过大，请选择较小的截图")
            image.thumbnail((900, 900))
            image = ImageOps.exif_transpose(image)
            if "A" in image.getbands() or "transparency" in image.info:
                rgba = image.convert("RGBA")
                image = Image.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            return np.asarray(image.convert("RGB"))
    except (OSError, TypeError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取这张图片，请使用有效的图片文件") from exc


def _trim(image):
    """Find the artwork inside a mostly uniform white, dark or coloured border."""
    h, w = image.shape[:2]
    if min(h, w) < 8:
        return image
    border = np.concatenate([image[0], image[-1], image[:, 0], image[:, -1]])
    background = np.median(border, axis=0)
    low, high = tuple(background - 22), tuple(background + 22)
    if np.mean(np.max(abs(border - background), axis=1) > 22) > .25:
        return image
    mask = cv2.inRange(image, low, high) == 0
    ys = np.flatnonzero(mask.sum(axis=1) >= max(1, w // 300))
    xs = np.flatnonzero(mask.sum(axis=0) >= max(1, h // 300))
    if len(xs) < 3 or len(ys) < 3:
        return image
    if xs[-1] - xs[0] > .98 * w and ys[-1] - ys[0] > .98 * h:
        return image
    cropped = image[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1]
    # Trimming a plain rectangle down to a solid swatch loses its only shape.
    if cv2.meanStdDev(cropped)[1].max() < 3:
        return image
    return cropped


def _quantize(values):
    scale = 127 / max(float(np.abs(values).max()), 1e-6)
    return np.rint(values * scale).astype(np.int8).tobytes()


def _describe(image):
    h, w = image.shape[:2]
    aspect = int(np.clip(round(20 * np.log2(w / h)) + 128, 0, 255))
    interp = cv2.INTER_AREA if min(h, w) >= 128 else cv2.INTER_LINEAR
    lab = cv2.cvtColor(cv2.resize(image, (128, 128), interpolation=interp), cv2.COLOR_RGB2Lab)
    colors = cv2.resize(lab, (8, 8), interpolation=cv2.INTER_AREA)

    # Use all Lab channels for edges so differently coloured shapes of equal
    # brightness survive. Double the angle to identify opposite edge directions.
    gx = cv2.Sobel(lab, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(lab, cv2.CV_32F, 0, 1)
    xx = np.einsum("ijk,ijk->ij", gx, gx)
    yy = np.einsum("ijk,ijk->ij", gy, gy)
    xy = np.einsum("ijk,ijk->ij", gx, gy)
    angle = cv2.phase(xx - yy, 2 * xy) * (3 / np.pi)
    magnitude = np.maximum(0, np.sqrt(xx + yy) - 10)
    hog = []
    for direction in range(6):
        distance = np.abs(angle - direction)
        vote = magnitude * np.maximum(0, 1 - np.minimum(distance, 6 - distance))
        hog.append(cv2.resize(vote, (8, 8), interpolation=cv2.INTER_AREA))
    edges = np.sqrt(cv2.resize(magnitude, (16, 16), interpolation=cv2.INTER_AREA))
    edges -= edges.mean()

    # A signed low-frequency hash keeps the strength of each component.
    # Removing the DC term makes it insensitive to overall brightness.
    small = cv2.resize(lab, (16, 16), interpolation=cv2.INTER_AREA).astype(np.float32)
    channel = small.std(axis=(0, 1)).argmax()
    dct = cv2.dct(small[:, :, channel])[:12, :12]
    dct[0, 0] = 0
    dct = np.sign(dct) * np.sqrt(np.abs(dct))
    return (_quantize(np.sqrt(hog)) + _quantize(edges) + _quantize(dct)
            + colors.tobytes() + bytes([aspect]))


def feature(png_bytes: bytes) -> bytes:
    """Return a versioned 1,958-byte fingerprint. Pillow detects the actual format."""
    image = _decode(png_bytes)
    full = _describe(image)
    cropped = _trim(image)
    return _MAGIC + full + (full if cropped is image else _describe(cropped))


def _cosine(q, data):
    dot = np.einsum("ij,j->i", data, q)
    size = np.sqrt(np.einsum("ij,ij->i", data, data) * np.dot(q, q))
    return np.clip(dot / np.maximum(size, 1), -1, 1)


def _compare(q, data):
    orient = _cosine(q[:_HOG], data[:, :_HOG])
    edges = _cosine(q[_HOG:_EDGES], data[:, _HOG:_EDGES])
    shape = _cosine(q[_EDGES:_DCT], data[:, _EDGES:_DCT])
    # A recolour can reverse contrast. Keep that match slightly below an
    # identical layout in the same colour scheme.
    shape = np.maximum(shape, -.88 * shape)
    error = np.abs(data[:, _DCT:_COLOR] - q[_DCT:_COLOR]).mean(axis=1)
    color = np.exp(-error / 35)
    ratio = np.abs(data[:, _COLOR] - q[_COLOR])
    score = .43 * orient**2 + .18 * np.maximum(edges, 0) + .24 * shape + .15 * color
    if not q[:_HOG].any():
        score = np.where(data[:, :_HOG].any(axis=1), .1 * color, color)
    return score * (1 - .12 * np.minimum(ratio / 30, 1))


def rank(query_feature: bytes, features: list[bytes]) -> list[float]:
    """Return aligned similarity scores on a 0–100 scale. Invalid index rows score 0."""
    def valid(blob):
        return blob and len(blob) == _SIZE and blob.startswith(_MAGIC)

    if not valid(query_feature):
        raise ValueError("查询图片特征无效")
    if not features:
        return []
    # Keep descriptor sections signed, Lab pixels and aspect unsigned.
    blobs = [query_feature] + [f if valid(f) else bytes(_SIZE) for f in features]
    packed = np.frombuffer(b"".join(blobs), np.uint8).reshape(len(blobs), _SIZE)
    views = packed[:, len(_MAGIC):].reshape(-1, _WIDTH)
    data = views.astype(np.float32)
    data[:, :_DCT] = views[:, :_DCT].view(np.int8)
    scores = _compare(data[0], data[2:])
    if not np.array_equal(data[0], data[1]):
        scores = np.maximum(scores, _compare(data[1], data[2:]))
    best = np.clip(scores.reshape(-1, 2).max(axis=1) * 100, 0, 100)
    return [100.0 if f == query_feature else round(float(score), 2) if valid(f) else 0.0
            for f, score in zip(features, best)]
