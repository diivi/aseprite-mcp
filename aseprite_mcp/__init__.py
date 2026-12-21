"""Aseprite MCP - Model Context Protocol implementation for Aseprite."""

import re

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from .core.offload import off_loop


INSTRUCTIONS = """\
Tools for drawing and animating pixel art in Aseprite. Sprites are small (16-64 px; a scene with a \
character needs 128 px or more): work in passes and check each one.
Use absolute paths. Before risky changes create_snapshot. Prefer batch_operations for multiple edits;
use explicit layer_name and frame_index. For references use pixelate_image and match_reference_palette.
Use check_loop_continuity, check_foot_sliding and animation_contact_sheet to inspect motion.

1. Plan: write down the pixel box of each part (head, torso, legs, weapon) first; leave a 1-2 px margin.
2. Silhouette in one flat color. Use shape tools (draw_line_at, draw_ellipse_at, fill_area_at) for big \
forms and draw_rows for details: rows of characters plus a colour legend, like ASCII art. Hands, faces, \
animals and handles under ~12 px are drawn pixel by pixel with draw_rows, never built from shapes. \
Clean edges: equal steps on straight diagonals (1-1-1, 2-2-2), gradual steps on curves (1,2,3 not 1,3,1), \
no L-shaped doubles on 1 px lines, no lone pixels.
3. Palette before color: one generate_color_ramp (steps=3-4) per material, 8-16 colors in total. \
Neighbouring materials must differ in lightness, not just hue.
4. Flats, then shade from one light (top-left): highlight on the lit side, shadow on the far side and \
under overhangs (chin, arms). Pillow shading (light center, dark ring at the edge) is wrong. \
No dithering or anti-aliasing on sprites under 32 px.
5. Outline in one dark color (darkest ramp step or near-black), never lighter than the fill \
(selective outlines only on larger sprites). outline_cel adds 1 px outside the shape (region= for one object).
6. After every pass: view_sprite (region="x,y,w,h" to zoom into a detail), get_color_stats to catch \
stray colors, and lint_sprite for detached parts and stray pixels by coordinate. Fix before going on. \
If it does not read, change the shape, not the details.
7. Objects sit fully on their surfaces, away from edges, and parts stay attached: a handle touches its \
mug, leaves grow from their pot.

Reach for these before writing Lua: draw_rows / read_rows (pixels as text), draw_frames (a whole animation as text), draw_text (numbers, labels), \
replace_color / remap_colors_in_cel_range (hit flashes, recolours), export_animation / export_tag (GIF \
previews, scaled, on a background), compare_frames and get_bounds (did a part move? where is it?). \
run_lua_script is the last resort.

Animate pose to pose: redraw each key pose (anticipation, action, follow-through) on its own frame, \
with the whole body involved and the feet on one ground line unless airborne. copy_frame, \
erase_region the part that moves, then redraw it. Tween or offset cels only for rigid objects and \
secondary motion, never as the main motion. Soft bodies (slimes, jelly) squash and stretch 30-50% \
and change shape on every frame in the air. Call animation_workflow_guide before animating \
(use_case "idle" for idle and breathing loops).
"""

# Preserve the legacy Python string API while reporting failures over MCP.
_ERROR = re.compile(
    r'^(?:Failed\b|ERROR:|Error drawing|Invalid\b|Unknown\b|Unsupported\b|Script failed|'
    r'Too many frames|Image would be larger|No .+ data returned|Export reported|'
    r'(?:File|Image|Directory|Layer|Output file) .+ (?:not found|already exists)$|'
    r'(?:Frame|Region) .+ (?:out of range|is outside)|(?:Polygon|Path) requires|'
    r'[\w /]+ (?:cannot be empty|must (?:be|use|end|start|have)))', re.I,
)


class SpriteServer(FastMCP):
    def add_tool(self, fn, *args, **kwargs):
        """Register `fn` so that it never blocks the event loop (core/offload.py)."""
        return super().add_tool(off_loop(fn), *args, **kwargs)

    async def call_tool(self, name, arguments):
        result = await super().call_tool(name, arguments)
        content = result[0] if isinstance(result, tuple) else result
        if isinstance(content, list) and len(content) == 1:
            text = getattr(content[0], 'text', '')
            if _ERROR.match(text):
                return CallToolResult(content=content, isError=True)
        return result


mcp = SpriteServer("aseprite", instructions=INSTRUCTIONS)

__version__ = "0.1.0"
__author__ = "Divyansh Singh"
