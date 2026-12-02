from struct import unpack_from

from PIL import Image

from .preview_image import MAX_FRAME_PIXELS, check_size, decompress, opacity


def apply_palette(colors, kind, data):
    if kind == 0x2019:
        first, last = unpack_from("<II", data, 4)
        if not first <= last < 256:
            raise ValueError("Indexed palette is out of range")
        offset = 20
        for index in range(first, last + 1):
            flags, *rgba = unpack_from("<H4B", data, offset)
            colors[index] = tuple(rgba)
            offset += 6
            if flags & 1:
                offset += 2 + unpack_from("<H", data, offset)[0]
        return

    packets = unpack_from("<H", data)[0]
    offset, index = 2, 0
    for _ in range(packets):
        skip, count = unpack_from("<BB", data, offset)
        index += skip
        offset += 2
        for _ in range(count or 256):
            rgb = unpack_from("<3B", data, offset)
            if kind == 0x0011:
                rgb = tuple(value * 255 // 63 for value in rgb)
            colors[index] = (*rgb, 255)
            index += 1
            offset += 3


def render_aseprite(data, warn, *, first_only=False):
    file_size, magic, count, width, height, depth, flags, speed = unpack_from("<I5HIH", data)
    if len(data) < 128 or file_size != len(data) or magic != 0xA5E0:
        raise ValueError("Invalid Aseprite header")
    if depth not in (8, 16, 32):
        raise ValueError("Unsupported Aseprite color depth")
    if first_only and count:
        count = 1
    check_size(width, height, count)

    transparent = data[28]
    colors = [(0, 0, 0, 255)] * 256
    layers = []
    cel_frames = []
    rendered = []
    frame_offset = 128
    cel_pixels = 0
    for _ in range(count):
        size, magic, chunk_count, duration, new_count = unpack_from("<I3H2xI", data, frame_offset)
        frame_end = frame_offset + size
        if size < 16 or frame_end > len(data) or magic != 0xF1FA:
            raise ValueError("Invalid Aseprite frame")
        cursor = frame_offset + 16
        cels = {}
        palettes = []
        for _ in range(new_count or chunk_count):
            size, kind = unpack_from("<IH", data, cursor)
            if size < 6 or cursor + size > frame_end:
                raise ValueError("Invalid Aseprite chunk")
            body = memoryview(data)[cursor + 6:cursor + size]
            cursor += size
            if kind == 0x2004:
                attributes, layer_type, level, blend, alpha = unpack_from("<3H4xHB", body)
                layers.append((attributes, layer_type, level, blend, alpha if flags & 1 else 255))
            elif kind == 0x2005:
                layer, x, y, alpha, cel_type, z = unpack_from("<HhhBHh", body)
                if cel_type == 1:
                    linked_frame = unpack_from("<H", body, 16)[0]
                    if linked_frame >= len(cel_frames) or layer not in cel_frames[linked_frame]:
                        raise ValueError("Invalid linked Aseprite frame")
                    image = cel_frames[linked_frame][layer][0]
                elif cel_type in (0, 2):
                    cel_width, cel_height = unpack_from("<2H", body, 16)
                    check_size(cel_width, cel_height)
                    cel_pixels += cel_width * cel_height
                    if cel_pixels > MAX_FRAME_PIXELS:
                        raise ValueError("Aseprite layers exceed the rendering limits")
                    expected = cel_width * cel_height * (depth // 8)
                    pixels = decompress(body[20:], expected) if cel_type == 2 else bytes(body[20:])
                    if len(pixels) != expected:
                        raise ValueError("Aseprite cel has an invalid size")
                    mode = {8: "P", 16: "LA", 32: "RGBA"}[depth]
                    image = Image.frombytes(mode, (cel_width, cel_height), pixels)
                else:
                    warn("Aseprite tilemap layers are omitted from the preview")
                    continue
                cels[layer] = (image, x, y, alpha, z)
            elif depth == 8 and kind in (0x0004, 0x0011, 0x2019):
                palettes.append((kind, body))
        if any(kind == 0x2019 for kind, _ in palettes):
            palettes = [(kind, body) for kind, body in palettes if kind == 0x2019]
        for kind, body in palettes:
            apply_palette(colors, kind, body)

        canvas = Image.new("RGBA", (width, height))
        visible = []
        groups = []
        for layer, (attributes, layer_type, level, blend, alpha) in enumerate(layers):
            del groups[level:]
            if len(groups) != level:
                raise ValueError("Invalid Aseprite layer nesting")
            enabled = bool(attributes & 1) and all(groups)
            if layer_type == 1:
                groups.append(enabled)
                if enabled and flags & 2 and (blend or alpha != 255):
                    warn("Aseprite group blending or opacity is approximated in this preview")
            if enabled and layer in cels:
                if blend:
                    warn("Aseprite layer blend modes are shown using normal blending")
                image, x, y, cel_alpha, z = cels[layer]
                visible.append((layer + z, z, attributes, image, x, y, alpha * cel_alpha // 255))
        for _, _, attributes, image, x, y, alpha in sorted(visible, key=lambda entry: entry[:2]):
            if image.mode == "P":
                palette = colors.copy()
                if not attributes & 8:
                    palette[transparent] = (0, 0, 0, 0)
                image = image.copy()
                image.putpalette(bytes(component for color in palette for component in color), "RGBA")
            canvas.alpha_composite(opacity(image.convert("RGBA"), alpha), (x, y))
        rendered.append((canvas, duration or speed or 100))
        cel_frames.append(cels)
        frame_offset = frame_end
    return rendered
