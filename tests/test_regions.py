import unittest
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from regions import crop, split_artwork


def png(image):
    stream = BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


def font(size):
    return ImageFont.truetype("msyhbd.ttc", size)


class ArtworkTests(unittest.TestCase):
    def test_framed_signs_of_different_sizes_and_material_notes(self):
        image = Image.new("RGB", (2400, 1880), "white")
        draw = ImageDraw.Draw(image)
        draw.text((160, 10), "户外防水背胶  各四张", font=font(85), fill="black")
        draw.text((70, 1050), "4 mm PVC", font=font(60), fill="black")
        originals = [(10, 180, 1180, 960), (1200, 180, 2380, 960), (20, 1200, 904, 1860)]
        for (x, y, r, b), title in zip(originals, ("已检", "待检", "材料标识牌")):
            draw.rectangle((x, y, r, b), outline="green", width=9)
            draw.rectangle((x, y, r, y + 90), fill="green")
            draw.text((x + 15, y + 12), "示例工程", font=font(42), fill="white")
            draw.text((x + 100, y + 300), title, font=font(120), fill="red")
        data = png(image)
        boxes = split_artwork(data)
        self.assertEqual(len(boxes), 3)
        for (x, y, r, b), (l, t, right, bottom) in zip(originals, boxes):
            self.assertTrue(0 <= l <= x < r < right <= image.width)
            self.assertTrue(0 <= t <= y < b < bottom <= image.height)
            self.assertLess(x - l, 24)
            self.assertLess(y - t, 24)
        self.assertLessEqual(boxes[0][2], boxes[1][0])

    def test_unframed_transparent_groups_with_small_print(self):
        image = Image.new("RGBA", (1400, 700), (12, 10, 50, 0))
        pen = ImageDraw.Draw(image)
        for x, y in ((32, 40), (730, 135), (110, 460)):
            pen.ellipse((x, y, x + 82, y + 82), fill="red")
            pen.text((x + 102, y), "云岭书店", font=font(54), fill="black")
            pen.text((x + 102, y + 69), "文创用品", font=font(24), fill="black")
        data = png(image)
        boxes = split_artwork(data)
        self.assertEqual(len(boxes), 3)
        pieces = crop(data, boxes)
        self.assertEqual(len(pieces), 3)
        for box, payload in zip(boxes, pieces):
            with Image.open(BytesIO(payload)) as piece:
                self.assertEqual(piece.mode, "RGBA")
                self.assertGreater(piece.width, 300)
                self.assertEqual(piece.tobytes(), image.crop(box).tobytes())

    def test_single_glyphs_do_not_become_individual_designs(self):
        for line in ("云岭书店", "口口口口", "四四四四"):
            image = Image.new("RGB", (640, 180), "white")
            draw = ImageDraw.Draw(image)
            for i, char in enumerate(line):
                draw.text((15 + i * 118, 12), char, font=font(100), fill="black")
            self.assertEqual(split_artwork(png(image)), [])

    def test_large_sheet_keeps_all_sixteen_designs_and_edge_coordinates(self):
        image = Image.new("RGB", (1220, 910), "white")
        draw = ImageDraw.Draw(image)
        for i in range(16):
            x, y = i % 4 * 310, i // 4 * 230
            draw.rectangle((x, y, x + 289, y + 219), fill="#206C7B")
            draw.text((x + 30, y + 40), str(i), font=font(55), fill="white")
        boxes = split_artwork(png(image))
        self.assertEqual(len(boxes), 16)
        for x, y, r, b in boxes:
            self.assertTrue(0 <= x < r <= image.width and 0 <= y < b <= image.height)

    def test_blank_or_compact_single_artwork(self):
        image = Image.new("RGB", (520, 700), "white")
        self.assertEqual(split_artwork(png(image)), [])
        draw = ImageDraw.Draw(image)
        draw.text((52, 30), "云岭书店", font=font(38), fill="black")
        draw.rectangle((40, 120, 480, 580), fill="blue")
        draw.text((83, 604), "图书新品发布会", font=font(34), fill="black")
        self.assertEqual(split_artwork(png(image)), [])
        self.assertEqual(split_artwork(b""), [])
        self.assertEqual(crop(b"", []), [])


if __name__ == "__main__":
    unittest.main()
