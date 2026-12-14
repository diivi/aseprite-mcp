"""Deterministic still image conversion. Never silently flatten a source animation."""
import json
import re
import struct
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from .. import mcp
from ..core.commands import AsepriteCommand
from ..core.storage import staged, reset_selection


def _size(width, height):
    if min(width, height) < 1 or max(width, height) > 16384 or width * height > 16_777_216:
        raise ValueError('Use positive dimensions up to 16 megapixels and 16384 per side')
    return width, height


def _load(filename):
    with Image.open(filename) as image:
        _size(*image.size)
        if getattr(image, 'n_frames', 1) > 1:
            raise ValueError('Use a still image or export one frame first')
        return ImageOps.exif_transpose(image).convert('RGBA')


def _save(image, source, output_filename, overwrite):
    target = Path(output_filename)
    if target.resolve() == Path(source).resolve():
        raise ValueError('Choose a separate output path')
    with staged(target, overwrite) as output:
        if target.suffix.lower() == '.png':
            image.save(output, 'PNG')
        elif target.suffix.lower() in ('.ase', '.aseprite'):
            tmp = output.with_name('source.png')
            image.save(tmp)
            ok, reason = AsepriteCommand.run_command(['--batch', str(tmp), '--save-as', str(output)])
            if not ok:
                raise ValueError(reason)
        else:
            raise ValueError('Output must be .png or .aseprite')
    reset_selection(output_filename)
    return json.dumps(dict(output=str(target), width=image.width, height=image.height))


def rgb(value):
    if not re.fullmatch('#[0-9a-fA-F]{6}', value):
        raise ValueError('Expected a #RRGGBB color')
    return tuple(bytes.fromhex(value[1:]))


def _palette(image, colors):
    if not 1 <= colors <= 256:
        raise ValueError('colors must be 1-256')
    # Fully transparent pixels must not consume palette slots. Sample large references.
    sample = image.copy()
    sample.thumbnail((1024, 1024), Image.Resampling.NEAREST)
    visible = bytearray()
    for r, g, b, a in struct.iter_unpack('4B', sample.tobytes()):
        if a:
            visible.extend((r, g, b))
    if not visible:
        raise ValueError('No visible pixels in reference sample')
    strip = Image.frombytes('RGB', (len(visible) // 3, 1), bytes(visible))
    indexed = strip.quantize(colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    return [pixel for _, pixel in sorted(indexed.convert('RGB').getcolors(256), reverse=True)]


def _match(image, palette):
    if not 1 <= len(palette) <= 256:
        raise ValueError('Palette needs 1-256 colors')
    source = image.convert('RGB')
    colors = source.getcolors(maxcolors=4096)
    if colors is not None:
        # Pillow's fast RGB cube rounds away close shades, even exact palette hits.
        # For pixel art map each distinct color once with full channel precision.
        lookup = {}
        for _, (r, g, b) in colors:
            lookup[r, g, b] = bytes(min(palette, key=lambda c: (
                (c[0] - r) ** 2 + (c[1] - g) ** 2 + (c[2] - b) ** 2)))
        mapped = bytearray()
        for pixel in struct.iter_unpack('3B', source.tobytes()):
            mapped.extend(lookup[pixel])
        out = Image.frombytes('RGB', image.size, bytes(mapped))
    else:
        table = Image.new('P', (1, 1))
        table.putpalette(bytes(v for item in palette + [palette[0]] * (256 - len(palette)) for v in item))
        out = source.quantize(palette=table, dither=Image.Dither.NONE).convert('RGB')
    out.putalpha(image.getchannel('A'))
    return out


def _remove(image, color, tolerance, connected):
    if not 0 <= tolerance <= 255:
        raise ValueError('tolerance must be 0-255')
    channels = ImageChops.difference(image.convert('RGB'), Image.new('RGB', image.size, rgb(color))).split()
    distance = ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2])
    mask = distance.point(lambda v: 255 if v <= tolerance else 0)
    if connected:
        border = ImageOps.expand(mask, border=1, fill=255)
        ImageDraw.floodfill(border, (0, 0), 128)
        mask = ImageOps.crop(border, 1).point(lambda v: 255 if v == 128 else 0)
    image.paste((0, 0, 0, 0), mask=mask)
    return image


def _clean(image, threshold, remove_isolated):
    if not 1 <= threshold <= 255:
        raise ValueError('alpha_threshold must be 1-255')
    alpha = image.getchannel('A').point(lambda v: 255 if v >= threshold else 0)
    if remove_isolated:
        padded = ImageOps.expand(alpha, border=1, fill=0)
        neighbors = padded.filter(ImageFilter.Kernel((3, 3), [1, 1, 1, 1, 0, 1, 1, 1, 1], scale=1))
        alpha = ImageChops.darker(alpha, ImageOps.crop(neighbors, 1))
    image.putalpha(alpha)
    image.paste((0, 0, 0, 0), mask=ImageOps.invert(alpha))
    return image


@mcp.tool()
async def extract_reference_palette(filename: str, colors: int = 16) -> str:
    """Extract up to 256 visible RGB colors by frequency from a still image. Returns a JSON hex list."""
    return json.dumps(['#%02X%02X%02X' % c for c in _palette(_load(filename), colors)])


@mcp.tool()
async def resize_nearest_neighbor(filename: str, output_filename: str, width: int, height: int,
                                  overwrite: bool = False) -> str:
    """Resize a still image without smoothing or palette changes. Output PNG or editable .aseprite."""
    image = _load(filename).resize(_size(width, height), Image.Resampling.NEAREST)
    return _save(image, filename, output_filename, overwrite)


@mcp.tool()
async def remove_background(filename: str, output_filename: str, color: str, tolerance: int = 0,
                            connected: bool = True, overwrite: bool = False) -> str:
    """Clear a #RRGGBB background (max channel difference 0-255). By default only clear edge-connected regions."""
    return _save(_remove(_load(filename), color, tolerance, connected), filename, output_filename, overwrite)


@mcp.tool()
async def clean_pixel_art(filename: str, output_filename: str, alpha_threshold: int = 128,
                          remove_isolated: bool = False, overwrite: bool = False) -> str:
    """Make alpha binary. Optionally remove single pixels with no opaque 8-neighbor (may remove stars)."""
    return _save(_clean(_load(filename), alpha_threshold, remove_isolated), filename, output_filename, overwrite)


@mcp.tool()
async def match_reference_palette(filename: str, output_filename: str, reference: str = '',
                                  palette: list[str] | None = None, colors: int = 16,
                                  overwrite: bool = False) -> str:
    """Map to a reference image OR explicit #RRGGBB palette, preserving alpha, without dithering."""
    if bool(reference) == (palette is not None):
        raise ValueError('Provide exactly one of reference or palette')
    target = _palette(_load(reference), colors) if reference else [rgb(c) for c in palette]
    return _save(_match(_load(filename), target), filename, output_filename, overwrite)


@mcp.tool()
async def pixelate_image(filename: str, output_filename: str, width: int, height: int,
                         colors: int = 16, background: str = '', tolerance: int = 0,
                         alpha_threshold: int = 128, remove_isolated: bool = False,
                         palette: list[str] | None = None, overwrite: bool = False) -> str:
    """Still reference to pixel art: optional edge color key, BOX downsample, hard alpha, palette reduction.
    Output .png or .aseprite. Pass a #RRGGBB palette to share colors across assets instead of deriving colors.
    """
    image = _load(filename)
    if background:
        _remove(image, background, tolerance, True)
    image = _clean(image.resize(_size(width, height), Image.Resampling.BOX), alpha_threshold, remove_isolated)
    target = _palette(image, colors) if palette is None else [rgb(c) for c in palette]
    return _save(_match(image, target), filename, output_filename, overwrite)
