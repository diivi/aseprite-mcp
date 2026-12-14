"""Pixel-based animation diagnostics. Warnings are measurements, not artistic judgments."""
import json
import statistics
import tempfile
from pathlib import Path

from .. import mcp
from ..core.storage import sprite_header, staged
from .animation import get_sprite_info
from .snapshots import pixel_delta
from .view import _export, view_sprite


async def _clip(filename, tag):
    header = sprite_header(Path(filename))
    if not tag:
        return 1, header['frames'], 'forward'
    info = json.loads(await get_sprite_info(filename))
    for entry in info['tags']:
        if entry['name'] == tag:
            return entry['from'], entry['to'], entry['direction']
    raise ValueError('Tag not found: ' + tag)


def render_frames(filename, layer_name, start, end):
    header = sprite_header(Path(filename))
    count = end - start + 1
    if count > 512 or count * header['width'] * header['height'] > 16_777_216:
        raise ValueError('Select a shorter clip (512 frames, 16 megapixels total)')
    frames = {}
    chunk = max(1, 16384 // header['width'])
    for first in range(start, end + 1, chunk):
        with tempfile.TemporaryDirectory() as tmp:
            result = _export(filename, layer_name, (first, min(first + chunk - 1, end)), tmp)
            if isinstance(result, str):
                raise ValueError(result)
            data, layers = result
            if layer_name and not layers:
                raise ValueError('Layer not found: ' + layer_name)
            frames.update(data)
    if len(frames) != count:
        raise ValueError('Incomplete frame render')
    return frames


@mcp.tool()
async def check_loop_continuity(filename: str, tag: str = '', layer_name: str = '',
                                max_jump_ratio: float = 2.0, min_changed_pixels: int = 1) -> str:
    """Compare the playback seam to typical adjacent RGBA differences (including ping-pong order).
    Flag a seam above max_jump_ratio times the median and at least min_changed_pixels. Reports timing too.
    """
    if not 0 < max_jump_ratio <= 1000 or min_changed_pixels < 1:
        raise ValueError('Specify positive thresholds')
    start, end, direction = await _clip(filename, tag)
    if start == end:
        raise ValueError('Choose a clip with at least two frames')
    frames = render_frames(filename, layer_name, start, end)
    order = list(frames)
    if 'reverse' in direction:
        order.reverse()
    if 'pingpong' in direction:
        order.extend(order[-2:0:-1])
    typical = statistics.median(pixel_delta(frames[a][0], frames[b][0])['changed_pixels']
                                for a, b in zip(order, order[1:]))
    last, first = order[-1], order[0]
    seam = pixel_delta(frames[last][0], frames[first][0])
    changed = seam['changed_pixels']
    return json.dumps(dict(seam=seam, from_frame=last, to_frame=first, direction=direction,
                           median_changed_pixels=typical, duplicate_endpoints=changed == 0,
                           duration_ms=[frames[last][1], frames[first][1]],
                           warning=changed >= min_changed_pixels and changed > typical * max_jump_ratio))


@mcp.tool()
async def check_foot_sliding(filename: str, layer_name: str, tag: str = '', ground_y: int | None = None,
                             tolerance_px: float = 1, travel_x_per_frame: float = 0,
                             contact_height: int = 1) -> str:
    """Track one foot layer's ground-contact center across consecutive source frames (0-based ground_y).
    Auto ground = lowest opaque row. Add expected world travel in px/frame. Airborne gaps reset tracking.
    Use a separate layer per foot; this heuristic cannot infer anatomy from a whole sprite.
    """
    if not layer_name or not 0 <= tolerance_px <= 16384 or not -16384 <= travel_x_per_frame <= 16384:
        raise ValueError('Specify a foot layer and finite pixel tolerances')
    start, end, _ = await _clip(filename, tag)
    frames = render_frames(filename, layer_name, start, end)
    height = frames[start][0].height
    masks = {i: frame.getchannel('A') for i, (frame, _) in frames.items()}
    if ground_y is None:
        bottoms = [bounds[3] - 1 for mask in masks.values() if (bounds := mask.getbbox())]
        if not bottoms:
            raise ValueError('No visible foot pixels')
        ground_y = max(bottoms)
    if not 0 <= ground_y < height or not 1 <= contact_height <= ground_y + 1:
        raise ValueError('Ground or contact band outside canvas')
    contacts, slips = [], []
    previous = None
    for index, mask in masks.items():
        box = mask.crop((0, ground_y + 1 - contact_height, mask.width, ground_y + 1)).getbbox()
        if not box:
            previous = None
            continue
        x = (box[0] + box[2] - 1) / 2
        contacts.append([index, x])
        if previous is not None:
            drift = x - previous + travel_x_per_frame
            if abs(drift) > tolerance_px:
                slips.append({'from': index - 1, 'to': index, 'drift_px': drift})
        previous = x
    return json.dumps(dict(ground_y=ground_y, contacts=contacts, slips=slips,
                           warning=bool(slips), insufficient_contacts=not any(
                               b[0] == a[0] + 1 for a, b in zip(contacts, contacts[1:]))))


@mcp.tool()
async def animation_contact_sheet(filename: str, tag: str = '', layer_name: str = '', scale: int = 0,
                                  samples: int = 16, output_filename: str = '', overwrite: bool = False):
    """Return a labeled PNG with timings. Sample evenly including both endpoints of long tags (2-16 samples)."""
    if not 2 <= samples <= 16:
        raise ValueError('samples must be 2-16')
    start, end, direction = await _clip(filename, tag)
    count = min(samples, end - start + 1)
    indexes = [start + round(i * (end - start) / max(1, count - 1)) for i in range(count)]
    if 'reverse' in direction:
        indexes.reverse()
    result = await view_sprite(filename, ','.join(map(str, indexes)), layer_name, scale, False, False)
    if isinstance(result, str):
        raise ValueError(result)
    if output_filename:
        if Path(output_filename).suffix.lower() != '.png':
            raise ValueError('Output must be .png')
        with staged(output_filename, overwrite) as out:
            out.write_bytes(result[1].data)
    return result
