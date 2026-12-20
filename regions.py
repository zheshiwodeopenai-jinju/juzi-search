"""Locate distinct pieces on a rendered CDR canvas. All box ends are exclusive."""

import math

import cv2
import numpy as np


def _decode(png):
    if not png:
        return None
    try:
        return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error:
        return None


def _ink(img):
    """Ignore RGB data hidden under transparent pixels and near-white antialiasing."""
    if img.dtype == np.uint16:
        img = cv2.convertScaleAbs(img, alpha=1 / 257)
    if img.ndim == 2:
        return cv2.inRange(img, 0, 240)
    if img.shape[2] == 3:
        return cv2.bitwise_not(cv2.inRange(img, (241,) * 3, (255,) * 3))
    opaque = cv2.inRange(img, (0, 0, 0, 32), (255,) * 4)
    white = cv2.inRange(img, (241, 241, 241, 0), (255,) * 4)
    ink = cv2.bitwise_and(opaque, cv2.bitwise_not(white))
    # White artwork can itself be the subject on a transparent canvas.
    if cv2.countNonZero(ink) < ink.size * .001 and cv2.countNonZero(opaque) < opaque.size * .95:
        return opaque
    return ink


def _area(box):
    return (box[2] - box[0]) * (box[3] - box[1])


def _gap(a, b):
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def _frames(mask, edge):
    """Closed outside borders carry a stronger grouping signal than internal text."""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    framed = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if min(w, h) < .018 * edge or w * h < .0018 * edge * edge:
            continue
        if cv2.contourArea(contour) > .87 * (w - 1) * (h - 1):
            # Box-like Chinese glyphs (口、四) and isolated strokes need to
            # stay in their text run. A framed sign usually encloses other ink.
            if max(w, h) < .25 * edge:
                patch = mask[y:y+h, x:x+w]
                if ((max(w, h) > 4 * min(w, h) or cv2.countNonZero(patch) < .84 * w * h)
                        and cv2.connectedComponents(patch)[0] <= 2):
                    continue
            framed.append((x, y, x + w, y + h))
            mask[y:y+h, x:x+w] = 0
    return framed


def _near(a, b, edge):
    ax, ay, ar, ab = a
    bx, by, br, bb = b
    dx, dy = max(ax, bx) - min(ar, br), max(ay, by) - min(ab, bb)
    if dx <= 0 and dy <= 0:
        return True
    shorter_h = min(ab - ay, bb - by)
    # Reunite tracked letters and adjacent lines, while keeping a larger
    # horizontal or vertical gutter between independent drafts.
    if dy < -.3 * shorter_h:
        return dx < min(.06 * edge, max(.022 * edge, .48 * shorter_h))
    if dx < -.2 * min(ar - ax, br - bx):
        return dy < min(.045 * edge, max(.025 * edge, .65 * shorter_h))
    return False


def _groups(mask, edge):
    if not cv2.countNonZero(mask):
        return []
    # Dilation joins strokes, not every white gap in the artwork. Padding first
    # lets us recover exact bounds even for designs at the edge of the render.
    rx, ry = max(1, round(.011 * edge)), max(1, round(.008 * edge))
    padded = cv2.copyMakeBorder(mask, ry, ry, rx, rx, cv2.BORDER_CONSTANT)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2 * rx + 1, 2 * ry + 1))
    contours, _ = cv2.findContours(cv2.dilate(padded, kernel), cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
    parts = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        w -= 2 * rx
        h -= 2 * ry
        if w * h > .00025 * edge * edge and min(w, h) >= .005 * edge:
            parts.append((x, y, x + w, y + h))
    groups = []
    for box in sorted(parts, key=_area, reverse=True)[:150]:
        i = 0
        while i < len(groups):
            other = groups[i]
            if _near(box, other, edge):
                groups.pop(i)
                box = (min(box[0], other[0]), min(box[1], other[1]),
                       max(box[2], other[2]), max(box[3], other[3]))
                i = 0
            else:
                i += 1
        groups.append(box)
    return groups


def split_artwork(png_bytes: bytes) -> list[tuple[int, int, int, int]]:
    """Return distinct pieces in reading order, or [] for a single draft."""
    image = _decode(png_bytes)
    if image is None or min(image.shape[:2]) < 24:
        return []
    height, width = image.shape[:2]
    scale = min(1., 1440 / max(width, height))
    if scale < 1:
        image = cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))),
                           interpolation=cv2.INTER_AREA)
    mask = _ink(image)
    edge = max(mask.shape)
    framed = _frames(mask, edge)
    biggest = max(map(_area, framed), default=0)
    # Reject title glyphs shaped like boxes beside much larger signs.
    boxes = [b for b in framed if _area(b) >= .025 * biggest]
    loose = _groups(mask, edge)
    dominant = max(biggest, max(map(_area, loose), default=0))
    for box in loose:
        w, h = box[2] - box[0], box[3] - box[1]
        if min(w, h) < .016 * edge or max(w, h) < .08 * edge or w * h < .004 * mask.size:
            continue
        # Material/size annotations above a row of framed designs are already
        # searchable in the full canvas. Don't index those as separate drafts.
        if biggest and (min(w, h) < .17 * math.sqrt(biggest) or w * h < .085 * biggest):
            continue
        if (dominant > .25 * mask.size and w * h < .35 * dominant
                and min(w, h) < .26 * math.sqrt(dominant)):
            continue
        boxes.append(box)
    if len(boxes) < 2:
        return []
    if len(boxes) == 2 and len(framed) < 2 and _gap(*boxes) < .05 * edge:
        return []
    boxes.sort(key=lambda b: (round(b[1] / (.012 * edge)), b[0]))
    result = []
    for box in boxes:
        x, y, right, bottom = box
        pad = max(1, round(min(right - x, bottom - y) * .022))
        for other in boxes:
            if other == box:
                continue
            pad = min(pad, max(0, (_gap(box, other) - 1) // 2))
        result.append((max(0, math.floor((x - pad) / scale)), max(0, math.floor((y - pad) / scale)),
                       min(width, math.ceil((right + pad) / scale)),
                       min(height, math.ceil((bottom + pad) / scale))))
    return result


def crop(png_bytes: bytes, boxes) -> list[bytes]:
    """Decode once and encode lossless crops, preserving the original alpha channel."""
    if not boxes:
        return []
    image = _decode(png_bytes)
    if image is None:
        return []
    result = []
    for x, y, right, bottom in boxes:
        region = image[max(0, y):max(0, bottom), max(0, x):max(0, right)]
        if not region.size:
            raise ValueError("裁切范围超出画面")
        ok, png = cv2.imencode(".png", region, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if not ok:
            raise ValueError("分区图像编码失败")
        result.append(png.tobytes())
    return result
