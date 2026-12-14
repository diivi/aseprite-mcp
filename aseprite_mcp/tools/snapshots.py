"""Immutable, per-source snapshots stored outside the asset tree."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from PIL import ImageChops

from .. import mcp
from ..core.storage import staged, sprite_header, revision, reset_selection
from .view import _export


def _store(path):
    root = Path(os.getenv('ASEPRITE_SNAPSHOT_DIR', Path.home() / '.aseprite-mcp' / 'snapshots'))
    return root / hashlib.sha256(os.fsencode(path.resolve())).hexdigest()


def _digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _capture(path, label):
    if path.suffix.lower() not in ('.aseprite', '.ase') or path.is_symlink():
        raise ValueError('Snapshot requires a regular .aseprite or .ase file')
    before = revision(path)
    header = sprite_header(path)
    if len(label) > 200:
        raise ValueError('Label exceeds 200 characters')
    root = _store(path)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    key = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        copy = Path(tmp) / 'sprite.aseprite'
        shutil.copyfile(path, copy)
        if before != revision(path):
            raise ValueError('Sprite changed while taking snapshot')
        info = dict(id=key, label=label, created=datetime.now(timezone.utc).isoformat(),
                    sha256=_digest(copy), **header)
        (Path(tmp) / 'info.json').write_text(json.dumps(info), encoding='utf-8')
        os.rename(tmp, root / key)
    return info


def _load(path, key):
    if not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('Invalid snapshot ID')
    directory = _store(path) / key
    sprite = directory / 'sprite.aseprite'
    info = json.loads((directory / 'info.json').read_text(encoding='utf-8'))
    if info['id'] != key or _digest(sprite) != info['sha256']:
        raise ValueError('Snapshot checksum mismatch')
    sprite_header(sprite)
    return sprite


@mcp.tool()
async def create_snapshot(filename: str, label: str = '') -> str:
    """Save an exact persistent .aseprite checkpoint including layers, tags and palettes. Returns JSON with id."""
    return json.dumps(_capture(Path(filename), label))


@mcp.tool()
async def list_snapshots(filename: str) -> str:
    """List this sprite path's checkpoints, newest first, even after the source was deleted."""
    entries = [json.loads(f.read_text(encoding='utf-8')) for f in _store(Path(filename)).glob('*/info.json')
               if re.fullmatch('[0-9a-f]{32}', f.parent.name)]
    return json.dumps(sorted(entries, key=lambda entry: entry['created'], reverse=True))


@mcp.tool()
async def restore_snapshot(filename: str, snapshot_id: str) -> str:
    """Verify and restore a checkpoint. Automatically save the current file first and return its undo_id."""
    path = Path(filename)
    saved = _load(path, snapshot_id)
    with staged(path, overwrite=True) as new:
        undo = _capture(path, 'Before restore ' + snapshot_id)['id'] if path.exists() else None
        shutil.copyfile(saved, new)
    reset_selection(filename)
    return json.dumps({'restored': snapshot_id, 'undo_id': undo})


def pixel_delta(left, right):
    # ImageChops.getbbox defaults to comparing alpha alone for RGBA.
    channels = ImageChops.difference(left, right).split()
    mask = channels[0]
    for channel in channels[1:]:
        mask = ImageChops.lighter(mask, channel)
    return {'changed_pixels': left.width * left.height - mask.histogram()[0], 'bounds': mask.getbbox()}


@mcp.tool()
async def compare_snapshots(filename: str, snapshot_id: str, other_id: str = '', frame_index: int = 1) -> str:
    """Compare whole-file identity, dimensions, frames and one composited frame. Empty other_id means current."""
    path = Path(filename)
    a = _load(path, snapshot_id)
    b = _load(path, other_id) if other_id else path
    left, right = sprite_header(a), sprite_header(b)
    result = dict(identical=_digest(a) == _digest(b), left=left, right=right, frame=frame_index)
    if not 1 <= frame_index <= min(left['frames'], right['frames']):
        raise ValueError('Frame must exist in both versions')
    if (left['width'], left['height']) != (right['width'], right['height']):
        return json.dumps(dict(result, changed_pixels=None, reason='canvas size changed'))
    images = []
    for source in (a, b):
        with tempfile.TemporaryDirectory() as tmp:
            data = _export(str(source), '', (frame_index, frame_index), tmp)
            if isinstance(data, str):
                raise ValueError(data)
            images.append(data[0][frame_index][0])
    return json.dumps(dict(result, **pixel_delta(*images)))
