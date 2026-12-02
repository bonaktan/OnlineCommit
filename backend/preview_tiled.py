from base64 import b64decode
from pathlib import PurePosixPath
from struct import error as StructError, iter_unpack
from xml.etree import ElementTree
import posixpath
import zlib

from PIL import Image, ImageChops, ImageColor

from .preview_aseprite import render_aseprite
from .preview_image import MAX_MAP_PIXELS, MAX_PIXELS, check_size, decompress, opacity, raster


class XMLTree(ElementTree.TreeBuilder):
    def doctype(self, name, public_id, system_id):
        raise ValueError("Tiled XML document type declarations are unsupported")


def tiled_xml(data, root_tag):
    root = ElementTree.fromstring(data, parser=ElementTree.XMLParser(target=XMLTree()))
    if root.tag != root_tag:
        raise ValueError(f"Expected a Tiled {root_tag} file")
    return root


def integer(node, name, default=0):
    return int(node.get(name, default))


def offset(node, axis):
    return round(float(node.get(f"offset{axis}", "0")))


def reference(path, source, read, warn):
    source = source.replace("\\", "/")
    if source.startswith("/") or ":" in source or "\x00" in source:
        warn(f"Unsupported dependency path: {source}")
        return None, None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), source))
    if not resolved.startswith("assets/"):
        warn(f"Dependency is outside assets/: {source}")
        return None, None
    data = read(resolved)
    if data is None:
        warn(f"Missing dependency: {resolved}")
    return resolved, data


def load_image(path, node, read, warn):
    source = node.get("source")
    if not source:
        warn("Embedded Tiled images are unsupported")
        return None
    resolved, data = reference(path, source, read, warn)
    if data is None:
        return None
    try:
        if PurePosixPath(resolved).suffix.lower() in (".ase", ".aseprite"):
            image = render_aseprite(data, lambda message: warn(f"{resolved}: {message}"), first_only=True)[0][0]
        else:
            image = raster(data, first_only=True)
    except (OSError, ValueError, IndexError, StructError, zlib.error, Image.DecompressionBombError):
        warn(f"Unable to render image dependency: {resolved}")
        return None
    if node.get("trans"):
        rgb = ImageColor.getrgb("#" + node.get("trans").lstrip("#"))
        mask = image.convert("RGB")
        channels = ImageChops.difference(mask, Image.new("RGB", mask.size, rgb)).split()
        different = ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2])
        image.putalpha(ImageChops.multiply(image.getchannel("A"), different.point([0] + [255] * 255)))
    return image


class Tileset:
    def __init__(self, root, path, read, warn):
        self.width = integer(root, "tilewidth")
        self.height = integer(root, "tileheight")
        check_size(self.width, self.height)
        self.spacing = integer(root, "spacing")
        self.margin = integer(root, "margin")
        self.columns = integer(root, "columns")
        self.count = integer(root, "tilecount")
        if self.spacing < 0 or self.margin < 0 or self.columns < 0 or self.count < 0:
            raise ValueError("Invalid Tiled tileset dimensions")
        self.atlas = None
        self.images = {}
        self.animation_starts = {}
        tile_offset = root.find("tileoffset")
        self.offset = (
            (integer(tile_offset, "x"), integer(tile_offset, "y")) if tile_offset is not None else (0, 0)
        )
        atlas = root.find("image")
        if atlas is not None:
            self.atlas = load_image(path, atlas, read, warn)
            if self.atlas is not None:
                if not self.columns:
                    self.columns = (self.atlas.width - 2 * self.margin + self.spacing) // (self.width + self.spacing)
                if not self.count:
                    rows = (self.atlas.height - 2 * self.margin + self.spacing) // (self.height + self.spacing)
                    self.count = rows * self.columns
                if self.columns <= 0 or self.count <= 0:
                    raise ValueError("Tileset image has no complete tiles")
        for tile in root.findall("tile"):
            image = tile.find("image")
            if image is not None:
                self.images[integer(tile, "id")] = load_image(path, image, read, warn)
            frame = tile.find("animation/frame")
            if frame is not None:
                self.animation_starts[integer(tile, "id")] = integer(frame, "tileid")
                warn("Tiled tile animation is shown as a still image")

    def tile(self, index):
        index = self.animation_starts.get(index, index)
        if index in self.images:
            return self.images[index]
        if self.atlas is None or not 0 <= index < self.count:
            return None
        row, col = divmod(index, self.columns)
        x = self.margin + col * (self.width + self.spacing)
        y = self.margin + row * (self.height + self.spacing)
        if x + self.width > self.atlas.width or y + self.height > self.atlas.height:
            return None
        return self.atlas.crop((x, y, x + self.width, y + self.height))

    def preview(self):
        # Preserve tile ID positions in both previews, including gaps in image collections.
        count = max(self.count, max(self.images, default=-1) + 1)
        if not count:
            if self.atlas is None:
                raise ValueError("Tileset has no renderable images")
            return [(self.atlas, 100)], None
        columns = min(self.columns or 8, count)
        rows = (count + columns - 1) // columns
        check_size(columns * self.width, rows * self.height)
        if count > 65_536:
            raise ValueError("Tileset contains too many tiles to preview")
        image = Image.new("RGBA", (columns * self.width, rows * self.height))
        for index in range(count):
            tile = self.tile(index)
            if tile is not None:
                row, col = divmod(index, columns)
                tile = tile.crop((0, 0, min(tile.width, self.width), min(tile.height, self.height)))
                image.alpha_composite(tile, (col * self.width, row * self.height))
        return [(image, 100)], (self.width, self.height)


def tile_values(node, encoding, compression, count):
    if not 0 < count <= MAX_PIXELS:
        raise ValueError("Tiled layer exceeds the rendering limits")
    if encoding == "csv" and not compression:
        values = [int(value) for value in (node.text or "").split(",") if value.strip()]
    elif encoding == "base64":
        data = b64decode("".join((node.text or "").split()), validate=True)
        if compression in ("zlib", "gzip"):
            data = decompress(data, count * 4, wbits=31 if compression == "gzip" else 15)
        elif compression:
            raise ValueError(f"Unsupported Tiled compression: {compression}")
        if len(data) != count * 4:
            raise ValueError("Tiled layer data has an invalid size")
        values = [gid for (gid,) in iter_unpack("<I", data)]
    elif not encoding and not compression:
        values = [integer(tile, "gid") for tile in node.findall("tile")]
    else:
        raise ValueError(f"Unsupported Tiled layer encoding: {encoding}")
    if len(values) != count or any(not 0 <= gid <= 0xFFFFFFFF for gid in values):
        raise ValueError("Tiled layer data has an invalid size or tile ID")
    return values


def map_layers(root, warn, depth=0, x=0, y=0, alpha=255):
    if depth > 32:
        raise ValueError("Tiled layer nesting exceeds the rendering limits")
    for node in root:
        if node.tag not in ("layer", "imagelayer", "objectgroup", "group") or node.get("visible") == "0":
            continue
        position = (x + offset(node, "x"), y + offset(node, "y"))
        layer_alpha = max(0, min(255, round(alpha * float(node.get("opacity", "1")))))
        if node.get("tintcolor") or node.get("mode", "normal") != "normal":
            warn("Tiled layer tint or blend mode is omitted")
        if node.tag == "group":
            yield from map_layers(node, warn, depth + 1, *position, layer_alpha)
        else:
            yield node, position, layer_alpha


def tile_positions(cols, rows, order, isometric):
    if isometric:
        # A screen row contains the cells with the same column + row.
        for diagonal in range(cols + rows - 1):
            for col in range(max(0, diagonal - rows + 1), min(cols, diagonal + 1)):
                yield col, diagonal - col
        return
    row_range = range(rows) if order.endswith("down") else reversed(range(rows))
    for row in row_range:
        col_range = range(cols) if order.startswith("right") else reversed(range(cols))
        for col in col_range:
            yield col, row


def render_map(root, path, read, warn):
    orientation = root.get("orientation", "orthogonal")
    infinite = root.get("infinite") == "1"
    if orientation not in ("orthogonal", "isometric") or (orientation == "isometric" and infinite):
        raise ValueError(f"Unsupported Tiled map orientation or layout: {orientation}")
    isometric = orientation == "isometric"
    tw, th = integer(root, "tilewidth"), integer(root, "tileheight")
    check_size(tw, th)
    map_cols, map_rows = integer(root, "width"), integer(root, "height")
    origin_x = map_rows * tw // 2 if isometric else 0

    def project(col, row):
        if isometric:
            return origin_x + (col - row) * tw // 2 - tw // 2, (col + row) * th // 2
        return col * tw, row * th

    def layer_bounds(col, row, cols, rows, x=0, y=0):
        if isometric:
            left, _ = project(col, row + rows - 1)
            right, _ = project(col + cols - 1, row)
            _, top = project(col, row)
            _, bottom = project(col + cols - 1, row + rows - 1)
        else:
            left, top = project(col, row)
            right, bottom = project(col + cols - 1, row + rows - 1)
        return x + left, y + top, x + right + tw, y + bottom + th

    bounds = [layer_bounds(0, 0, map_cols, map_rows)] if not infinite else []
    tilesets = []
    for node in root.findall("tileset"):
        first = integer(node, "firstgid")
        dependency = path
        if node.get("source"):
            dependency, content = reference(path, node.get("source"), read, warn)
            if content is None:
                tilesets.append((first, None))
                continue
            try:
                node = tiled_xml(content, "tileset")
            except (ValueError, ElementTree.ParseError) as exc:
                warn(f"Unable to render tileset dependency {dependency}: {exc}")
                tilesets.append((first, None))
                continue
        tilesets.append((first, Tileset(node, dependency, read, warn)))
    tilesets.sort(key=lambda entry: entry[0], reverse=True)

    layers = []
    tile_budget = 0
    for node, (x, y), alpha in map_layers(root, warn):
        if node.tag == "objectgroup":
            if len(node.findall("object")):
                warn("Tiled object layers are omitted from the preview")
            continue
        if node.tag == "imagelayer":
            image_node = node.find("image")
            image = load_image(path, image_node, read, warn) if image_node is not None else None
            if image is not None:
                if node.get("repeatx") == "1" or node.get("repeaty") == "1":
                    warn("Tiled repeating image layers are shown once")
                x += integer(node, "x")
                y += integer(node, "y")
                bounds.append((x, y, x + image.width, y + image.height))
                layers.append((image, x, y, alpha))
            continue
        data = node.find("data")
        if data is None:
            continue
        for chunk in data.findall("chunk") or [data]:
            dimension = node if chunk is data else chunk
            cols, rows = integer(dimension, "width"), integer(dimension, "height")
            if not cols or not rows:
                continue
            tile_budget += cols * rows
            if tile_budget > MAX_PIXELS:
                raise ValueError("Tiled map has too many tiles to preview")
            try:
                values = tile_values(chunk, data.get("encoding"), data.get("compression"), cols * rows)
            except (ValueError, OverflowError) as exc:
                warn(str(exc))
                continue
            col, row = integer(dimension, "x"), integer(dimension, "y")
            bounds.append(layer_bounds(col, row, cols, rows, x, y))
            layers.append(((cols, rows, col, row, values), x, y, alpha))

    left = min((region[0] for region in bounds), default=0)
    top = min((region[1] for region in bounds), default=0)
    right = max((region[2] for region in bounds), default=tw)
    bottom = max((region[3] for region in bounds), default=th)
    check_size(max(1, right - left), max(1, bottom - top), max_pixels=MAX_MAP_PIXELS)
    background = root.get("backgroundcolor", "#00000000")
    if len(background) == 9:
        background = "#" + background[3:] + background[1:3]
    canvas = Image.new("RGBA", (max(1, right - left), max(1, bottom - top)), background)
    cache = {}
    order = root.get("renderorder", "right-down")
    for content, x, y, alpha in layers:
        if isinstance(content, Image.Image):
            canvas.alpha_composite(opacity(content, alpha), (x - left, y - top))
            continue
        cols, rows, start_col, start_row, values = content
        for col, row in tile_positions(cols, rows, order, isometric):
            encoded = values[row * cols + col]
            if not encoded:
                continue
            if encoded not in cache:
                gid = encoded & 0x0FFFFFFF
                tile = None
                for first, tileset in tilesets:
                    if gid < first:
                        continue
                    tile = tileset.tile(gid - first) if tileset else None
                    break
                if tile is not None:
                    if encoded & 0x20000000:
                        tile = tile.transpose(Image.Transpose.TRANSPOSE)
                    if encoded & 0x80000000:
                        tile = tile.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                    if encoded & 0x40000000:
                        tile = tile.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                    tile_x, tile_y = tileset.offset
                else:
                    warn(f"Missing Tiled tile for GID {gid}")
                    tile_x = tile_y = 0
                if len(cache) < 256:
                    cache[encoded] = tile, tile_x, tile_y
            else:
                tile, tile_x, tile_y = cache[encoded]
            if tile is not None:
                screen_x, screen_y = project(start_col + col, start_row + row)
                canvas.alpha_composite(
                    opacity(tile, alpha),
                    (x - left + screen_x + tile_x, y - top + screen_y + th - tile.height + tile_y),
                )
    return [(canvas, 100)], (left, top)


def render_tiled(path, data, read, warn):
    if PurePosixPath(path).suffix.lower() == ".tsx":
        return Tileset(tiled_xml(data, "tileset"), path, read, warn).preview()
    return render_map(tiled_xml(data, "map"), path, read, warn)
