"""Portable art direction and asset handoff. No runtime or engine conventions."""
import json
import struct
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import mcp
from ..core.storage import sprite_header, staged
from .export import export_spritesheet
from .motion import render_frames
from .reference import rgb
from .slices import list_slices


class Style(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    palette: list[str] = Field(default_factory=list, max_length=256)
    width: int | None = Field(default=None, ge=1)
    height: int | None = Field(default=None, ge=1)
    padding: int = Field(default=0, ge=0)
    max_colors: int = Field(default=256, ge=1, le=256)
    hard_alpha: bool = True
    notes: str = Field(default='', max_length=4096)

    @field_validator('palette')
    @classmethod
    def validate_colors(cls, values):
        for value in values:
            rgb(value)
        return list(dict.fromkeys(c.upper() for c in values))


@mcp.tool()
async def save_style_profile(profile_filename: str, rules: Style, overwrite: bool = False) -> str:
    """Save a shareable JSON art profile. Optional #RRGGBB palette, width/height, transparent padding,
    max_colors across all frames, hard_alpha and freeform artist notes. Notes aren't machine enforced.
    """
    if Path(profile_filename).suffix.lower() != '.json':
        raise ValueError('Profile must be .json')
    with staged(profile_filename, overwrite) as path:
        path.write_text(rules.model_dump_json(indent=2) + '\n', encoding='utf-8')
    return profile_filename


@mcp.tool()
async def validate_sprite_style(filename: str, profile_filename: str) -> str:
    """Check all visible frames against shared JSON rules; report bad frames, palette drift and transparent margins."""
    rules = Style.model_validate_json(Path(profile_filename).read_text(encoding='utf-8'))
    header = sprite_header(Path(filename))
    issues = []
    for key in ('width', 'height'):
        expected = getattr(rules, key)
        if expected and header[key] != expected:
            issues.append({'rule': key, 'expected': expected, 'actual': header[key]})
    allowed = {rgb(color) for color in rules.palette}
    colors = set()
    for index, (image, _) in render_frames(filename, '', 1, header['frames']).items():
        alpha = image.getchannel('A')
        bounds = alpha.getbbox()
        if bounds and min(bounds[0], bounds[1], image.width - bounds[2], image.height - bounds[3]) < rules.padding:
            issues.append({'rule': 'padding', 'frame': index, 'bounds': bounds})
        if rules.hard_alpha and any(alpha.histogram()[1:-1]):
            issues.append({'rule': 'hard_alpha', 'frame': index})
        unexpected = set()
        for r, g, b, a in struct.iter_unpack('4B', image.tobytes()):
            if not a:
                continue
            color = (r, g, b)
            if len(colors) <= rules.max_colors:
                colors.add(color)
            if allowed and color not in allowed and len(unexpected) < 16:
                unexpected.add('#%02X%02X%02X' % color)
        if unexpected:
            issues.append({'rule': 'palette', 'frame': index, 'examples': sorted(unexpected)})
    if len(colors) > rules.max_colors:
        issues.append({'rule': 'max_colors', 'limit': rules.max_colors})
    return json.dumps({'valid': not issues, 'issues': issues, 'notes': rules.notes})


@mcp.tool()
async def export_asset_pack(filenames: list[str], output_directory: str, padding: int = 0,
                            profile_filename: str = '') -> str:
    """Build a new engine-neutral directory with PNG sheets, native JSON and a manifest (durations/tags in JSON).
    Includes named slices and slice-local pivots; name slices hitbox:<name> for static rectangles.
    Optional profile rejects nonconforming assets before publishing. Never replace an existing directory.
    """
    dest = Path(output_directory).absolute()
    if not 1 <= len(filenames) <= 100 or not 0 <= padding <= 256:
        raise ValueError('Use 1-100 sprites and 0-256 pixels of spacing')
    if dest.exists() or dest.is_symlink():
        raise FileExistsError('Choose a new directory')
    dest.parent.mkdir(parents=True, exist_ok=True)
    assets = {}
    names = set()
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        root = Path(tmp) / 'pack'
        root.mkdir()
        for filename in filenames:
            name = Path(filename).stem
            if name.casefold() in names or name.casefold() == 'manifest' or not name:
                raise ValueError(f'Duplicate or reserved asset name: {name}')
            names.add(name.casefold())
            info = sprite_header(Path(filename))
            if profile_filename:
                report = json.loads(await validate_sprite_style(filename, profile_filename))
                if not report['valid']:
                    raise ValueError(f'{name} violates style: {report["issues"][:3]}')
            png, meta = name + '.png', name + '.json'
            result = await export_spritesheet(filename, str(root / png), 'rows', str(root / meta),
                                              padding=padding, list_tags=True)
            if not result.startswith('Sprite sheet exported'):
                raise ValueError(result)
            data = json.loads((root / meta).read_text(encoding='utf-8'))
            if len(data['frames']) != info['frames']:
                raise ValueError(f'Incomplete sheet: {name}')
            slices = json.loads(await list_slices(filename))
            hitboxes = [item for item in slices if item['name'].startswith('hitbox:')]
            assets[name] = dict(image=png, data=meta, slices=slices, hitboxes=hitboxes, **info)
        manifest = {'version': 1, 'assets': assets}
        (root / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        root.rename(dest)
    return str(dest / 'manifest.json')
