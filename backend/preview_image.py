from io import BytesIO
import zlib

from PIL import Image, ImageSequence


MAX_PIXELS = 4_194_304
MAX_MAP_PIXELS = 12_582_912
MAX_FRAME_PIXELS = 16_777_216
MAX_FRAMES = 240


def check_size(width, height, frames=1, *, max_pixels=MAX_PIXELS):
    if (
        not 0 < width <= 8192
        or not 0 < height <= 8192
        or width * height > max_pixels
        or not 0 < frames <= MAX_FRAMES
        or width * height * frames > MAX_FRAME_PIXELS
    ):
        raise ValueError("Preview dimensions or frame count exceed the rendering limits")


def decompress(data, expected, *, wbits=zlib.MAX_WBITS):
    decoder = zlib.decompressobj(wbits)
    result = decoder.decompress(data, expected + 1)
    if len(result) != expected or not decoder.eof:
        raise ValueError("Compressed image or tile data has an invalid size")
    return result


def raster(data, *, first_only=False):
    with Image.open(BytesIO(data)) as image:
        check_size(*image.size, 1 if first_only else getattr(image, "n_frames", 1))
        if first_only:
            return image.convert("RGBA")
        return [
            (frame.convert("RGBA"), int(frame.info.get("duration") or 100))
            for frame in ImageSequence.Iterator(image)
            if frame.tell() != 0 or not frame.info.get("default_image")
        ]


def opacity(image, amount):
    if amount == 255:
        return image
    result = image.copy()
    result.putalpha(image.getchannel("A").point([value * amount // 255 for value in range(256)]))
    return result
