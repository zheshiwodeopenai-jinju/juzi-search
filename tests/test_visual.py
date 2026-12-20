"""Render original artwork in memory and compare actual transformed image files."""

import unittest
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps

import visual


def poster(swapped=False, variant=False):
    image = Image.new("RGB", (640, 900), "white")
    pen = ImageDraw.Draw(image)
    dark, bright = ("#843862", "#208668") if swapped else ("#224076", "#f38842")
    font = ImageFont.truetype("msyhbd.ttc", 52)
    pen.text((55, 55), "城市书店", fill=dark, font=font)
    if variant:
        pen.rectangle((45, 185, 302, 795), fill=dark)
        pen.ellipse((325, 180, 604, 458), fill=bright)
        pen.ellipse((325, 495, 604, 773), fill=bright)
    else:
        pen.ellipse((52, 190, 455, 593), fill=dark)
        pen.polygon([(238, 552), (518, 144), (565, 552)], fill=bright)
        for x in range(60, 550, 60):
            pen.line((x, 668, x + 75, 777), fill=dark, width=16)
    pen.text((330, 805), "2026.12", fill=dark, font=font)
    return image


def logo():
    image = Image.new("RGBA", (430, 230))
    pen = ImageDraw.Draw(image)
    pen.polygon([(50, 117), (120, 35), (190, 117), (120, 195)], fill="#812933")
    pen.ellipse((100, 95, 140, 135), fill="white")
    pen.text((200, 88), "新街口", fill="#263737", font=ImageFont.truetype("msyh.ttc", 60))
    return image


def fingerprint(image, fmt="PNG"):
    buf = BytesIO()
    image.save(buf, fmt, quality=78)
    return visual.feature(buf.getvalue())


class VisualTests(unittest.TestCase):
    def test_scale_jpeg_and_recolour_beat_different_artwork(self):
        source = poster()
        query = fingerprint(source)
        small = fingerprint(source.resize((192, 270)), "JPEG")
        recolor = fingerprint(poster(swapped=True))
        changed = fingerprint(poster(variant=True))
        original, resized, other_color, changed_layout, other_logo = visual.rank(
            query, [query, small, recolor, changed, fingerprint(logo())])
        self.assertEqual(original, 100)
        self.assertLess(len(query), 3072)
        self.assertGreater(resized, 85)
        self.assertGreater(other_color, max(changed_layout, other_logo) + 10)

    def test_screenshot_in_dark_or_white_surround(self):
        source = poster()
        for surround in ("#383e46", "#ffffff"):
            capture = ImageOps.expand(source.resize((320, 450)), (131, 64, 85, 93), surround)
            match, distractor = visual.rank(fingerprint(capture),
                                             [fingerprint(source), fingerprint(poster(variant=True))])
            self.assertGreater(match, 85)
            self.assertGreater(match, distractor + 20)

    def test_transparent_logo_matches_printed_copy(self):
        design = logo()
        white = Image.new("RGB", (1000, 800), "white")
        white.paste(design, (490, 141), design.getchannel("A"))
        same, different = visual.rank(fingerprint(design), [fingerprint(white), fingerprint(poster())])
        self.assertGreater(same, 85)
        self.assertGreater(same, different + 30)

    def test_batch_alignment_and_invalid_rows(self):
        query, unrelated = fingerprint(poster()), fingerprint(logo())
        self.assertEqual(visual.rank(query, []), [])
        records = [query, unrelated, b"", b"old version"] * 64
        scores = visual.rank(query, records)
        self.assertEqual(len(records), len(scores))
        self.assertEqual(scores[::4], [100.] * 64)
        self.assertTrue(all(0 <= value < 80 for value in scores[1::4]))
        self.assertEqual(scores[2::4], [0.] * 64)
        self.assertEqual(scores[3::4], [0.] * 64)
        with self.assertRaises(ValueError):
            visual.feature(b"not an image")
        with self.assertRaises(ValueError):
            visual.rank(b"", records)

    def test_solid_colors(self):
        red, blue = [fingerprint(Image.new("RGB", (50, 30), color)) for color in ("red", "blue")]
        self.assertEqual(visual.rank(red, [red])[0], 100.)
        self.assertLess(visual.rank(red, [blue])[0], 50.)
        framed = Image.new("RGB", (600, 800), "white")
        framed.paste("black", (100, 100, 500, 700))
        solid = Image.new("RGB", (400, 600), "black")
        self.assertLess(visual.rank(fingerprint(framed), [fingerprint(solid)])[0], 50.)


if __name__ == "__main__":
    unittest.main()
