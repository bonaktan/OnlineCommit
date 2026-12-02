from base64 import b64encode
from collections.abc import Callable
from functools import lru_cache
from io import BytesIO
from pathlib import PurePosixPath
from struct import error as StructError
from xml.etree.ElementTree import ParseError
import zlib

from PIL import Image, ImageChops, ImageDraw

from .preview_aseprite import render_aseprite
from .preview_image import MAX_MAP_PIXELS, MAX_PIXELS, check_size, opacity, raster
from .preview_tiled import render_tiled


MAX_BATCH_PREVIEW_BYTES = 24 * 1024 * 1024

RASTER_EXTENSIONS = {".png", ".webp", ".gif", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".ico", ".apng"}
RENDER_ERRORS = (OSError, ValueError, OverflowError, SyntaxError, IndexError, StructError, ParseError,
                 Image.DecompressionBombError, zlib.error)


def png_url(image):
    with BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return "data:image/png;base64," + b64encode(buffer.getvalue()).decode("ascii")


def decode(path, data, read, warn):
    extension = PurePosixPath(path).suffix.lower()
    if extension in (".tmx", ".tsx"):
        return render_tiled(path, data, read, warn)
    if extension in (".ase", ".aseprite"):
        return render_aseprite(data, warn), None
    if extension in RASTER_EXTENSIONS:
        return raster(data), None
    warn("Preview is unavailable for this file format")
    return [], None


def encode(frames):
    if not frames:
        return None
    return {
        "width": frames[0][0].width,
        "height": frames[0][0].height,
        "frames": [{"src": png_url(image), "duration": duration} for image, duration in frames],
    }


def changed_mask(before, after):
    # Premultiply RGB so invisible color values do not show up as visual changes.
    channels = ImageChops.difference(before.convert("RGBa"), after.convert("RGBa")).split()
    greatest = channels[0]
    for channel in channels[1:]:
        greatest = ImageChops.lighter(greatest, channel)
    return greatest.point([0] + [255] * 255)


def compare(path, before, after, old_geometry, new_geometry):
    if not before or not after:
        return None
    extension = PurePosixPath(path).suffix.lower()
    kind = {".tmx": "regions", ".tsx": "tiles"}.get(extension, "pixels")
    old_x, old_y = (old_geometry or (0, 0)) if kind == "regions" else (0, 0)
    new_x, new_y = (new_geometry or (0, 0)) if kind == "regions" else (0, 0)
    left, top = min(old_x, new_x), min(old_y, new_y)
    width = max(max(image.width for image, _ in before) + old_x,
                max(image.width for image, _ in after) + new_x) - left
    height = max(max(image.height for image, _ in before) + old_y,
                 max(image.height for image, _ in after) + new_y) - top
    count = max(len(before), len(after))
    check_size(width, height, count, max_pixels=MAX_MAP_PIXELS if kind == "regions" else MAX_PIXELS)
    diff_frames = []
    for index in range(count):
        first = Image.new("RGBA", (width, height))
        second = Image.new("RGBA", (width, height))
        old_duration = new_duration = None
        old_size = new_size = None
        if index < len(before):
            image, old_duration = before[index]
            old_size = image.size
            first.paste(image, (old_x - left, old_y - top))
        if index < len(after):
            image, new_duration = after[index]
            new_size = image.size
            second.paste(image, (new_x - left, new_y - top))
        mask = changed_mask(first, second)
        pixels_changed = mask.getbbox() is not None
        geometry = new_geometry or old_geometry
        if pixels_changed and kind == "tiles" and geometry:
            tile_width, tile_height = geometry
            columns, rows = (width + tile_width - 1) // tile_width, (height + tile_height - 1) // tile_height
            highlighted = Image.new("L", (width, height))
            draw = ImageDraw.Draw(highlighted)
            for row in range(rows):
                for col in range(columns):
                    x, y = col * tile_width, row * tile_height
                    right = min(x + tile_width, width)
                    bottom = min(y + tile_height, height)
                    if mask.crop((x, y, right, bottom)).getbbox():
                        draw.rectangle((x, y, right - 1, bottom - 1), fill=255)
            mask = highlighted
        faded = opacity(second if new_duration is not None else first, 110)
        highlight = Image.new("RGBA", (width, height), (255, 63, 121, 255))
        highlight.putalpha(mask.point([0] + [180] * 255))
        diff_frames.append({
            "src": png_url(Image.alpha_composite(faded, highlight)),
            "changed": pixels_changed or old_duration != new_duration or old_size != new_size,
            "beforeDuration": old_duration,
            "afterDuration": new_duration,
        })
    return {"kind": kind, "width": width, "height": height, "frames": diff_frames}


def review_batch(files: dict[str, bytes], read_baseline: Callable[[str], bytes | None]) -> list[dict]:
    baseline = lru_cache(maxsize=128)(read_baseline)

    def staged(path):
        return files[path] if path in files else baseline(path)

    entries = []
    preview_bytes = 0
    for path, data in files.items():
        old_data = baseline(path)
        warnings = []

        def warn(message):
            if message not in warnings:
                if len(warnings) < 20:
                    warnings.append(message)
                elif len(warnings) == 20:
                    warnings.append("Further preview warnings omitted")

        def safe_decode(side, content, reader):
            try:
                return decode(path, content, reader, lambda message: warn(f"{side} preview: {message}"))
            except RENDER_ERRORS as exc:
                warn(f"{side} preview unavailable: {exc}")
                return [], None

        before_view = after_view = diff = None
        if preview_bytes < MAX_BATCH_PREVIEW_BYTES:
            before, old_geometry = (
                safe_decode("Before", old_data, baseline) if old_data is not None else ([], None)
            )
            after, new_geometry = safe_decode("After", data, staged)
            try:
                diff = compare(path, before, after, old_geometry, new_geometry)
            except RENDER_ERRORS as exc:
                warn(f"Diff unavailable: {exc}")
            before_view, after_view = encode(before), encode(after)
            del before, after
            preview_bytes += sum(
                len(frame["src"])
                for view in (before_view, after_view, diff)
                if view
                for frame in view["frames"]
            )
        if preview_bytes >= MAX_BATCH_PREVIEW_BYTES:
            warn("Preview omitted because this batch exceeds the rendered preview size limit")
            before_view = after_view = diff = None
        entries.append({
            "path": path, "exists": old_data is not None,
            "before": before_view, "after": after_view, "diff": diff, "warnings": warnings,
        })
    return entries
