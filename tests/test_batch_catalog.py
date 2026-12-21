"""Every allowed template must work inside one Lua program, without intermediate saves."""
import json

from conftest import ok, run
from aseprite_mcp.tools import animation, batch, canvas


def test_catalog_roundtrip(tmp_path):
    filename = str(tmp_path / 'catalog.aseprite')
    ok(run(canvas.create_canvas(32, 32, filename)))
    target = dict(layer_name='art', frame_index=1)
    bounds = dict(x=1, y=1, width=3, height=3)
    span = dict(layer_name='art', start_frame=1, end_frame=2)
    operations = [
        dict(type='add_group', group_name='parts'),
        dict(type='add_layer', layer_name='art'),
        dict(type='set_palette', colors=['#000000', '#123456', '#ABCDEF']),
        dict(type='draw_rows', **target, x=0, y=0, rows=['A'], legend={'A': '#123456'}),
        dict(type='draw_pixels_at', **target, pixels=[dict(x=0, y=1, color='#ABCDEF')]),
        dict(type='draw_line_at', **target, x1=1, y1=0, x2=6, y2=5),
        dict(type='draw_rectangle_at', **target, **bounds),
        dict(type='draw_circle_at', **target, center_x=6, center_y=6, radius=3),
        dict(type='draw_ellipse_at', **target, center_x=9, center_y=9, radius_x=2, radius_y=3),
        dict(type='fill_area_at', **target, x=2, y=2),
        dict(type='draw_iso_box', **target, x=14, y=14, z=0, w=2, d=2, h=3,
             top='#111111', left='#222222', right='#333333'),
        dict(type='copy_region', **target, **bounds, dest_x=14, dest_y=9),
        dict(type='move_region', **target, **bounds, dest_x=3, dest_y=9),
        dict(type='erase_region', **target, **bounds),
        dict(type='outline_cel', **target),
        dict(type='replace_color', **target, from_color='#000000', to_color='#FFFF00'),
        dict(type='adjust_hsl', **target, hue_shift=20),
        dict(type='flip_layer', **target),
        dict(type='rotate_layer', **target),
        dict(type='set_cel_opacity', **target, opacity=200),
        dict(type='set_cel_position', **target, x=0, y=0),
        dict(type='add_frame'),
        dict(type='add_frames', count=2),
        dict(type='set_frame_duration_all', duration_ms=100),
        dict(type='set_frame_duration', frame_index=1, duration_ms=80),
        dict(type='clear_cel', layer_name='art', frame_index=4),
        dict(type='create_cel', layer_name='art', frame_index=4),
        dict(type='copy_cel', layer_name='art', source_frame=1, target_frame=4),
        dict(type='copy_frame', source_frame=1, target_frame=3),
        dict(type='offset_cel_positions', **span, dx=1, dy=0),
        dict(type='tween_cel_positions_eased', **span, start_x=0, start_y=0, end_x=2, end_y=2),
        dict(type='set_tag', name='idle', from_frame=1, to_frame=4),
        dict(type='set_layer_visibility', layer_name='art', visible=True),
        dict(type='set_layer_opacity', layer_name='art', opacity=128),
        dict(type='duplicate_layer', layer_name='art'),
        dict(type='reorder_layer', layer_name='art', position=1),
        dict(type='rename_layer', layer_name='art', new_name='finished'),
        dict(type='create_slice', name='origin', **bounds),
        dict(type='set_slice_pivot', name='origin', x=1, y=1),
        dict(type='draw_frames', layer_name='extra', frames=[dict(rows=['X'])], legend={'X': '#00FF00'}),
    ]
    assert sorted(step['type'] for step in operations) == json.loads(run(batch.list_batch_operations()))
    result = run(batch.batch_operations(filename, operations))
    assert result.startswith('Applied'), result
    info = json.loads(run(animation.get_sprite_info(filename)))
    assert info['frames'] == 4 and info['tags'][0]['name'] == 'idle'
    assert any(layer['name'] == 'finished' and layer['opacity'] == 128 for layer in info['layers'])
