"""Compile validated, single-sprite tools into one isolated Aseprite run."""
import json
from functools import cache
from pathlib import Path

from pydantic import ConfigDict, validate_call

from .. import mcp
from ..core.commands import AsepriteCommand, batch_steps
from ..core.storage import sprite_header
from . import animation, canvas, drawing, fx, layers, palette, selection, slices, transform

# Deliberately not the MCP registry: no raw Lua, filesystem, process or nested batch calls.
_ALLOWED = {fn.__name__: fn for fn in (
    canvas.add_layer, canvas.add_group, canvas.add_frame, canvas.set_frame_duration,
    drawing.draw_rows, drawing.draw_frames, drawing.draw_pixels_at, drawing.draw_line_at, drawing.draw_circle_at,
    drawing.draw_rectangle_at, drawing.draw_ellipse_at, drawing.fill_area_at, drawing.draw_iso_box,
    animation.add_frames, animation.set_tag, animation.copy_frame, animation.copy_cel,
    animation.create_cel, animation.clear_cel, animation.set_cel_position, animation.set_cel_opacity,
    animation.set_layer_opacity, animation.set_layer_visibility, animation.set_frame_duration_all,
    animation.tween_cel_positions_eased, animation.offset_cel_positions,
    layers.rename_layer, layers.duplicate_layer, layers.reorder_layer,
    selection.erase_region, selection.copy_region, selection.move_region,
    fx.outline_cel, fx.replace_color, fx.adjust_hsl, palette.set_palette,
    slices.create_slice, slices.set_slice_pivot, transform.flip_layer, transform.rotate_layer,
)}


@cache
def _validated(name):
    return validate_call(_ALLOWED[name], config=ConfigDict(strict=True, allow_inf_nan=False))


async def _compile(filename, operations):
    steps = []
    token = batch_steps.set(steps)
    try:
        for index, op in enumerate(operations, 1):
            args = dict(op)
            name = args.pop('type', '')
            if name == 'outline':
                name = 'outline_cel'
            if name == 'add_layer' and 'name' in args and 'layer_name' not in args:
                args['layer_name'] = args.pop('name')
            if name not in _ALLOWED or 'filename' in args:
                raise ValueError(f'Step {index}: invalid operation {name!r} or filename override')
            if name == 'add_frames' and int(args.get('count', 0)) > 1000:
                raise ValueError(f'Step {index}: too many frames')
            try:
                result = await _validated(name)(filename, **args)
            except (TypeError, ValueError, KeyError) as exc:
                raise ValueError(f'Step {index} ({name}): {exc}') from exc
            if len(steps) != index:
                raise ValueError(f'Step {index} ({name}): {result}')
    finally:
        batch_steps.reset(token)
    return steps


@mcp.tool()
async def batch_operations(filename: str, operations: list[dict]) -> str:
    """Apply 1-128 edits to an existing sprite in order, with one launch and one atomic save.

    Each object has type=tool name and that tool's arguments except filename. Use explicit
    layer_name and frame_index. Example: [{"type":"add_layer","layer_name":"body"},
    {"type":"draw_rows","layer_name":"body","frame_index":1,"x":0,"y":0,"rows":["R"],
    "legend":{"R":"#FF0000"}}]. Use list_batch_operations for all supported names.
    Any validation or execution failure discards the entire batch.
    """
    if not 1 <= len(operations) <= 128 or len(json.dumps(operations)) > 2_000_000:
        return 'Invalid batch: use 1-128 operations and at most 2 MB of arguments'
    try:
        sprite_header(Path(filename))
        steps = await _compile(filename, operations)
    except (OSError, ValueError, TypeError) as exc:
        return f'Failed to compile batch: {exc}'
    # Each template has its own function scope, so locals and early returns cannot leak.
    script = '''
    local spr = app.activeSprite
    local function step(index, fn)
        local ok, err = pcall(fn, function(msg)
            if string.sub(tostring(msg),1,6) == 'ERROR:' then error(string.sub(msg,7),0) end
        end)
        if not ok then print('ERROR:Step '..index..': '..tostring(err)) end
        return ok
    end
    '''
    script += ''.join(f'if not step({i}, function(print)\n{body}\nend) then return end\n'
                      for i, body in enumerate(steps, 1))
    script += '\nspr:saveAs(spr.filename)\nprint("OK")'
    ok, output = AsepriteCommand.execute_lua_script_checked(script, filename)
    return f'Applied {len(steps)} operations to {filename}' if ok else f'Failed batch: {output}'


@mcp.tool()
async def list_batch_operations() -> str:
    """List the tool names accepted as type in batch_operations."""
    return json.dumps(sorted(_ALLOWED))
