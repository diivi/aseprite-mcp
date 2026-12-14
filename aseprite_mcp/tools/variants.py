"""Layer-preserving derivatives. Transform the sprite, not flattened preview frames."""
import json
import re
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path

from .. import mcp
from ..core.commands import AsepriteCommand, lua_escape
from ..core.lua import FIND_LAYER
from ..core.storage import staged, reset_selection, sprite_header
from .reference import rgb


_TRANSFORMS = {
    'original': '',
    'horizontal': 'app.command.Flip{target="sprite",orientation="horizontal"}',
    'vertical': 'app.command.Flip{target="sprite",orientation="vertical"}',
    'cw': 'app.command.Rotate{target="sprite",angle=90}',
    'ccw': 'app.command.Rotate{target="sprite",angle=-90}',
    'half_turn': 'app.command.Rotate{target="sprite",angle=180}',
}


def _derive(filename, output_filename, body, overwrite):
    target = Path(output_filename)
    sprite_header(Path(filename))
    if target.suffix.lower() not in ('.ase', '.aseprite') or target.resolve() == Path(filename).resolve():
        raise ValueError('Choose a different .aseprite output')
    script = 'local spr = app.activeSprite\n' + body + '\nspr:saveAs(spr.filename)\nprint("OK")'
    ok, reason = AsepriteCommand.write_sprite(script, filename, output_filename, overwrite)
    if not ok:
        raise ValueError(reason)
    reset_selection(output_filename)
    return str(target)


@mcp.tool()
async def mirror_animation(filename: str, output_filename: str, axis: str = 'horizontal',
                           overwrite: bool = False) -> str:
    """Mirror every layer and frame about the canvas center, keeping tags and timing, to a new .aseprite."""
    if axis not in ('horizontal', 'vertical'):
        raise ValueError('axis must be horizontal or vertical')
    return _derive(filename, output_filename, _TRANSFORMS[axis], overwrite)


@mcp.tool()
async def generate_direction_variants(filename: str, output_directory: str,
                                       variants: dict[str, str] | None = None, overwrite: bool = False) -> str:
    """Create named .aseprite variants by geometry, not inferred poses. Default: right-facing original + left.
    Map labels to original, horizontal, vertical, cw, ccw or half_turn. Use rotations for top-down sprites only.
    """
    if variants is None:
        variants = {'right': 'original', 'left': 'horizontal'}
    if not 1 <= len(variants) <= 16:
        raise ValueError('Supply 1-16 variants')
    source = Path(filename)
    sprite_header(source)
    outputs = {}
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        for label, transform in variants.items():
            if not re.fullmatch('[a-zA-Z0-9_-]{1,64}', label) or transform not in _TRANSFORMS:
                raise ValueError('Invalid direction name or transform')
            target = Path(output_directory) / f'{source.stem}_{label}.aseprite'
            if target.resolve() == source.resolve():
                raise ValueError('Cannot overwrite source')
            dest = stack.enter_context(staged(target, overwrite))
            if transform == 'original':
                shutil.copyfile(source, dest)
            else:
                file = Path(tmp) / target.name
                _derive(filename, str(file), _TRANSFORMS[transform], False)
                shutil.copyfile(file, dest)
            outputs[label] = str(target)
    for output in outputs.values():
        reset_selection(output)
    return json.dumps(outputs)


@mcp.tool()
async def recolor_character(filename: str, output_filename: str, mappings: dict[str, str],
                            layers: list[str] | None = None, overwrite: bool = False) -> str:
    """Create an RGB character variant. Replace #RRGGBB keys simultaneously, preserving alpha across frames.
    Optionally restrict to named image layers or group/child paths. Source remains unchanged.
    """
    if not 1 <= len(mappings) <= 256 or layers == []:
        raise ValueError('Specify 1-256 color pairs and at least one layer if filtering')
    pairs = []
    for src, dst in mappings.items():
        r, g, b = rgb(src)
        nr, ng, nb = rgb(dst)
        pairs.append(f'[pc.rgba({r},{g},{b},255)]={{{nr},{ng},{nb}}}')
    names = ','.join(f'"{lua_escape(name)}"' for name in (layers or []))
    body = FIND_LAYER + f'''
    if spr.colorMode ~= ColorMode.RGB then print('ERROR:RGB sprites only') return end
    local pc, wanted = app.pixelColor, {{}}
    local colors = {{{','.join(pairs)}}}
    for _,name in ipairs({{{names}}}) do
        local layer = find_layer(spr, name)
        if not layer or layer.isGroup then print('ERROR:Missing image layer: '..name) return end
        table.insert(wanted, layer)
    end
    local function selected(layer)
        if #wanted == 0 then return true end
        for _,item in ipairs(wanted) do if item == layer then return true end end
        return false
    end
    local seen, changed = {{}}, 0
    for _,cel in ipairs(spr.cels) do
        if selected(cel.layer) and not seen[cel.image.id] then
            if cel.layer.isTilemap then print('ERROR:Choose image layers, not tilemaps') return end
            local image = cel.image
            seen[image.id] = true
            for pixel in image:pixels() do
                local p = pixel()
                local alpha = pc.rgbaA(p)
                local c = colors[pc.rgba(pc.rgbaR(p),pc.rgbaG(p),pc.rgbaB(p),255)]
                if alpha > 0 and c then
                    pixel(pc.rgba(c[1],c[2],c[3],alpha))
                    changed = changed + 1
                end
            end
        end
    end
    if changed == 0 then print('ERROR:No matching visible pixels') return end
    '''
    return _derive(filename, output_filename, body, overwrite)
