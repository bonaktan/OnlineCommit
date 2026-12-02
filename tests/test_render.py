from base64 import b64decode
from io import BytesIO
import struct
import unittest
import zlib

from PIL import Image

from backend.render import review_batch


def png(color, size=(2, 2)):
    with BytesIO() as buffer:
        Image.new("RGBA", size, color).save(buffer, format="PNG")
        return buffer.getvalue()


def preview_pixel(preview, position, frame=0):
    content = b64decode(preview["frames"][frame]["src"].split(",", 1)[1])
    with Image.open(BytesIO(content)) as image:
        return image.getpixel(position)


def aseprite(color, durations):
    def chunk(kind, body):
        return struct.pack("<IH", 6 + len(body), kind) + body

    def cel(x, kind, body):
        return chunk(0x2005, struct.pack("<HhhBHh5x", 0, x, 0, 255, kind, 0) + body)

    def frame(duration, *chunks):
        body = b"".join(chunks)
        return struct.pack("<I3H6x", 16 + len(body), 0xF1FA, len(chunks), duration) + body

    layer = chunk(0x2004, struct.pack("<6HB3xH", 1, 0, 0, 0, 0, 0, 255, 1) + b"A")
    pixels = struct.pack("<2H", 1, 1) + zlib.compress(bytes(color))
    frames = frame(durations[0], layer, cel(0, 2, pixels))
    if len(durations) > 1:
        frames += frame(durations[1], cel(1, 1, struct.pack("<H", 0)))
    return struct.pack("<I5HIH108x", 128 + len(frames), 0xA5E0, len(durations), 2, 1, 32, 1, 100) + frames


class PreviewTests(unittest.TestCase):
    def test_raster_canvas_change_is_visible_in_diff_metadata(self):
        path = "assets/sprite.png"
        before = png((0, 0, 0, 0))
        after = png((0, 0, 0, 0), (3, 2))
        [entry] = review_batch({path: after}, lambda _: before)
        self.assertTrue(entry["exists"])
        self.assertEqual(entry["diff"]["width"], 3)
        self.assertTrue(entry["diff"]["frames"][0]["changed"])

    def test_linked_aseprite_frame_and_timing(self):
        path = "assets/sprite.aseprite"
        color = (255, 12, 34, 255)
        before = aseprite(color, [50, 65])
        after = aseprite(color, [50, 90])
        [entry] = review_batch({path: after}, lambda _: before)
        self.assertEqual(entry["warnings"], [])
        self.assertEqual(preview_pixel(entry["after"], (1, 0), 1), color)
        self.assertFalse(entry["diff"]["frames"][0]["changed"])
        changed = entry["diff"]["frames"][1]
        self.assertTrue(changed["changed"])
        self.assertEqual((changed["beforeDuration"], changed["afterDuration"]), (65, 90))

    def test_removed_aseprite_frame_remains_in_diff(self):
        path = "assets/sprite.ase"
        color = (50, 120, 60, 255)
        [entry] = review_batch(
            {path: aseprite(color, [50])}, lambda _: aseprite(color, [50, 65])
        )
        frame = entry["diff"]["frames"][1]
        self.assertEqual((frame["beforeDuration"], frame["afterDuration"]), (65, None))
        self.assertTrue(frame["changed"])

    def test_tiled_dependencies_use_snapshot_and_staged_overrides(self):
        path = "assets/maps/room.tmx"
        tileset = "assets/tiles/floor.tsx"
        image = "assets/textures/floor.png"
        room = b'''<map width="1" height="1" tilewidth="2" tileheight="2">
            <tileset firstgid="1" source="../tiles/floor.tsx"/>
            <layer width="1" height="1"><data encoding="csv">1</data></layer></map>'''
        floor = b'''<tileset tilewidth="2" tileheight="2" columns="1" tilecount="1">
            <image source="../textures/floor.png"/></tileset>'''
        baseline = {path: room, tileset: floor, image: png("red")}
        result = review_batch({path: room, tileset: floor, image: png("blue")}, baseline.get)
        map_review, tileset_review, _ = result
        for entry in (map_review, tileset_review):
            self.assertEqual(entry["warnings"], [])
            self.assertEqual(preview_pixel(entry["before"], (0, 0)), (255, 0, 0, 255))
            self.assertEqual(preview_pixel(entry["after"], (0, 0)), (0, 0, 255, 255))
            self.assertTrue(entry["diff"]["frames"][0]["changed"])
        self.assertEqual(map_review["diff"]["kind"], "regions")
        self.assertEqual(tileset_review["diff"]["kind"], "tiles")

    def test_tiled_tileset_uses_first_frame_of_aseprite_dependency(self):
        path = "assets/tiles/floor.tsx"
        image = "assets/textures/floor.ase"
        tileset = b'''<tileset tilewidth="2" tileheight="1" columns="0" tilecount="1">
            <tile id="0"><image source="../textures/floor.ase"/></tile></tileset>'''
        content = {path: tileset, image: aseprite((42, 84, 126, 255), [50, 90])}
        [entry] = review_batch({path: tileset}, content.get)
        self.assertEqual(entry["warnings"], [])
        self.assertEqual(preview_pixel(entry["after"], (0, 0)), (42, 84, 126, 255))
        self.assertEqual(preview_pixel(entry["after"], (1, 0)), (0, 0, 0, 0))

    def test_finite_isometric_tiled_map_projects_columns_diagonally(self):
        path = "assets/maps/iso.tmx"
        image = "assets/maps/sheet.png"
        room = b'''<map orientation="isometric" width="2" height="1" tilewidth="4" tileheight="2">
            <tileset firstgid="1" tilewidth="4" tileheight="2" tilecount="1" columns="1">
                <image source="sheet.png"/>
            </tileset>
            <layer width="2" height="1"><data encoding="csv">0,1</data></layer></map>'''
        [entry] = review_batch({path: room}, {image: png("red", (4, 2))}.get)
        self.assertEqual(entry["warnings"], [])
        self.assertEqual((entry["after"]["width"], entry["after"]["height"]), (6, 3))
        self.assertEqual(preview_pixel(entry["after"], (0, 0)), (0, 0, 0, 0))
        self.assertEqual(preview_pixel(entry["after"], (2, 1)), (255, 0, 0, 255))

    def test_tiled_reference_outside_assets_is_reported(self):
        path = "assets/room.tmx"
        room = b'''<map width="1" height="1" tilewidth="2" tileheight="2">
            <tileset firstgid="1" source="../private.tsx"/>
            <layer width="1" height="1"><data encoding="csv">1</data></layer></map>'''
        calls = []
        [entry] = review_batch({path: room}, calls.append)
        self.assertEqual(calls, [path])
        self.assertIn("outside assets/", entry["warnings"][0])

    def test_malformed_file_does_not_cancel_batch(self):
        [bad, good] = review_batch(
            {"assets/bad.ase": b"garbage", "assets/good.png": png("green")}, lambda _: None
        )
        self.assertIsNone(bad["after"])
        self.assertTrue(bad["warnings"])
        self.assertEqual(preview_pixel(good["after"], (0, 0)), (0, 128, 0, 255))

    def test_tiled_doctype_is_rejected(self):
        path = "assets/room.tmx"
        room = b'<!DOCTYPE map [<!ENTITY name "large">]><map>&name;</map>'
        [entry] = review_batch({path: room}, lambda _: None)
        self.assertIsNone(entry["after"])
        self.assertIn("document type", entry["warnings"][0])


if __name__ == "__main__":
    unittest.main()
