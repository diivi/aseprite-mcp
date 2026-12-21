"""Round-trip tests against real Aseprite, including failure boundaries."""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

from conftest import ok, run
from aseprite_mcp.core.commands import AsepriteCommand
from aseprite_mcp.core.storage import staged
from aseprite_mcp.tools import (
    animation, assets, batch, canvas, drawing, export, motion, pixel_read, reference,
    snapshots, variants,
)


@pytest.fixture
def art(tmp_path, monkeypatch):
    monkeypatch.setenv('ASEPRITE_SNAPSHOT_DIR', str(tmp_path / 'history'))
    name = str(tmp_path / 'kırmızı çizim.aseprite')
    ok(run(canvas.create_canvas(8, 6, name)))
    ok(run(batch.batch_operations(name, [
        {'type': 'add_layer', 'name': 'foot'},
        {'type': 'draw_rows', 'layer_name': 'foot', 'frame_index': 1, 'rows': ['R'],
         'legend': {'R': '#FF0000'}, 'x': 1, 'y': 4},
        {'type': 'add_frame'},
        {'type': 'set_frame_duration', 'frame_index': 2, 'duration_ms': 180},
        {'type': 'set_tag', 'name': 'idle', 'from_frame': 1, 'to_frame': 2},
    ])))
    return name


def color(filename, x, y, frame=1):
    return run(pixel_read.get_composite_pixel(filename, x, y, frame)).split()[0]


def test_no_clobber_and_explicit_overwrite(art):
    saved = Path(art).read_bytes()
    assert 'already exists' in run(canvas.create_canvas(2, 2, art))
    assert saved == Path(art).read_bytes()
    ok(run(canvas.create_canvas(2, 2, art, overwrite=True)))
    assert json.loads(run(animation.get_sprite_info(art)))['width'] == 2


def test_failed_and_concurrent_saves_never_replace_other_edits(art):
    source = Path(art)
    saved = source.read_bytes()
    with pytest.raises(ValueError, match='header'):
        with staged(source, True) as path:
            path.write_bytes(b'bad')
    assert source.read_bytes() == saved
    with pytest.raises(ValueError, match='changed'):
        with staged(source, True) as path:
            path.write_bytes(saved)
            source.write_bytes(b'other writer')
    assert source.read_bytes() == b'other writer'


def test_new_files_without_hard_links(tmp_path, monkeypatch):
    # exFAT, FAT32 and some network shares cannot hard-link.
    def unsupported(*_):
        raise OSError(45, 'Operation not supported')

    monkeypatch.setattr(os, 'link', unsupported)
    name = str(tmp_path / 'plain.aseprite')
    ok(run(canvas.create_canvas(4, 4, name)))
    saved = Path(name).read_bytes()
    assert 'already exists' in run(canvas.create_canvas(2, 2, name))
    assert saved == Path(name).read_bytes()
    with pytest.raises(FileExistsError):
        with staged(tmp_path / 'raced.png') as path:
            path.write_bytes(b'new')
            (tmp_path / 'raced.png').write_bytes(b'other writer')
    assert (tmp_path / 'raced.png').read_bytes() == b'other writer'


def test_session_selection_and_missing_layer(art):
    before = Path(art).read_bytes()
    assert run(canvas.set_layer(art, 'missing')).startswith('Failed')
    ok(run(canvas.set_layer(art, 'brush', True)))
    ok(run(canvas.set_frame(art, 2)))
    ok(run(drawing.draw_pixels(art, [{'x': 6, 'y': 5, 'color': '#123456'}])))
    assert color(art, 6, 5, 1) != '#123456'
    assert '#123456' in run(pixel_read.get_pixel_color(art, 6, 5, 'brush', 2))
    assert before != Path(art).read_bytes()


def test_draw_preserves_pixels_moved_off_canvas(art):
    ok(run(animation.set_cel_position(art, 'foot', 1, -3, 0)))
    ok(run(drawing.draw_pixels_at(art, 'foot', 1, [{'x': 7, 'y': 0, 'color': '#00FF00'}])))
    assert color(art, 7, 0) == '#00ff00'
    ok(run(animation.set_cel_position(art, 'foot', 1, 0, 0)))
    assert color(art, 1, 4) == '#ff0000'


def test_stale_files_do_not_prove_success(art, tmp_path):
    stale = tmp_path / 'bad_old.json'
    stale.write_text('original')
    assert run(export.export_sprite(art, str(tmp_path / 'bad'), 'json')).startswith('Failed')
    assert stale.read_text() == 'original'
    assert not (tmp_path / 'bad.json').exists()
    assert run(export.export_frame(art, 42, str(tmp_path / 'bad.png'))).startswith('Invalid')


def test_one_launch_and_runtime_rollback(art, monkeypatch):
    launches = []
    original = AsepriteCommand.run_command

    def record(args):
        launches.append(args)
        return original(args)

    monkeypatch.setattr(AsepriteCommand, 'run_command', staticmethod(record))
    ok(run(batch.batch_operations(art, [{'type': 'outline', 'layer_name': 'foot', 'frame_index': 1},
                                         {'type': 'add_frame'}])))
    assert len(launches) == 1
    before = Path(art).read_bytes()
    result = run(batch.batch_operations(art, [{'type': 'add_frame'},
                                             {'type': 'outline', 'layer_name': 'missing', 'frame_index': 1}]))
    assert 'Step 2' in result and len(launches) == 2
    assert Path(art).read_bytes() == before


@pytest.mark.parametrize('operation', [
    {'type': 'run_lua_script', 'script': 'print(1)'},
    {'type': 'add_frame', 'filename': 'different.aseprite'},
    {'type': 'add_frames', 'count': 'not a number'},
    {'type': 'draw_rows', 'layer_name': 'foot', 'frame_index': 1, 'rows': ['a'], 'legend': {}, 'x': 0, 'y': 0},
])
def test_batch_preflight(art, operation, monkeypatch):
    monkeypatch.setattr(AsepriteCommand, 'run_command', lambda *_: pytest.fail('Unexpected launch'))
    assert run(batch.batch_operations(art, [{'type': 'add_frame'}, operation])).startswith('Failed')


def test_snapshot_compare_restore_and_undo(art):
    original = Path(art).read_bytes()
    key = json.loads(run(snapshots.create_snapshot(art, 'first')))['id']
    ok(run(drawing.draw_pixels_at(art, 'foot', 1, [{'x': 1, 'y': 4, 'color': '#00ff00'}])))
    updated = Path(art).read_bytes()
    diff = json.loads(run(snapshots.compare_snapshots(art, key)))
    assert not diff['identical'] and diff['changed_pixels'] == 1
    undo = json.loads(run(snapshots.restore_snapshot(art, key)))['undo_id']
    assert original == Path(art).read_bytes()
    assert [s['id'] for s in json.loads(run(snapshots.list_snapshots(art)))] == [undo, key]
    run(snapshots.restore_snapshot(art, undo))
    assert updated == Path(art).read_bytes()
    Path(art).unlink()
    run(snapshots.restore_snapshot(art, key))
    assert original == Path(art).read_bytes()


def test_corrupt_snapshot_rejected(art):
    saved = Path(art).read_bytes()
    key = json.loads(run(snapshots.create_snapshot(art)))['id']
    (snapshots._store(Path(art)) / key / 'sprite.aseprite').write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='checksum'):
        run(snapshots.restore_snapshot(art, key))
    with pytest.raises(ValueError, match='Invalid'):
        run(snapshots.restore_snapshot(art, '../'))
    assert Path(art).read_bytes() == saved


def test_direction_recolor_and_timing(art, tmp_path):
    saved = Path(art).read_bytes()
    output = json.loads(run(variants.generate_direction_variants(art, str(tmp_path),
                             {'left': 'horizontal', 'down': 'cw', 'right': 'original'})))
    assert color(output['left'], 6, 4, 2) == '#ff0000'
    assert color(output['down'], 1, 1) == '#ff0000'
    assert Path(output['right']).read_bytes() == saved
    mirrored = run(variants.mirror_animation(art, str(tmp_path / 'flip.aseprite'), 'vertical'))
    assert color(mirrored, 1, 1) == '#ff0000'
    recolored = run(variants.recolor_character(art, str(tmp_path / 'blue.aseprite'),
                    {'#FF0000': '#0000FF', '#0000FF': '#00FF00'}, ['foot']))
    assert color(recolored, 1, 4, 2) == '#0000ff'
    for path in [*output.values(), mirrored, recolored]:
        info = json.loads(run(animation.get_sprite_info(path)))
        assert info['tags'][0]['name'] == 'idle' and len(info['layers']) == 2
        assert info['durations_ms'] == [100, 180]
    assert saved == Path(art).read_bytes()


def test_motion_measurements(art, tmp_path):
    # The cel is canvas-sized; its planted pixel starts at (1, 4).
    ok(run(animation.set_cel_position(art, 'foot', 2, 3, 0)))
    report = json.loads(run(motion.check_foot_sliding(art, 'foot', 'idle')))
    assert report['warning'] and report['slips'][0]['drift_px'] == 3
    assert not json.loads(run(motion.check_foot_sliding(art, 'foot', travel_x_per_frame=-3)))['warning']
    sheet = tmp_path / 'sheet.png'
    text, img = run(motion.animation_contact_sheet(art, 'idle', output_filename=str(sheet)))
    assert '1, 2' in text and img.data == sheet.read_bytes()
    loop = json.loads(run(motion.check_loop_continuity(art, 'idle')))
    assert loop['seam']['changed_pixels'] == 2 and loop['duration_ms'] == [180, 100]
    ok(run(batch.batch_operations(art, [{'type': 'add_frame'}, {'type': 'add_frame'}])))
    assert json.loads(run(motion.check_loop_continuity(art)))['warning']


def test_style_and_pack(art, tmp_path):
    profile = str(tmp_path / 'style.json')
    run(assets.save_style_profile(profile, assets.Style(palette=['#FF0000'], padding=1, width=8)))
    assert json.loads(run(assets.validate_sprite_style(art, profile)))['valid']
    ok(run(batch.batch_operations(art, [
        {'type': 'create_slice', 'name': 'hitbox:body', 'x': 1, 'y': 2, 'width': 2, 'height': 3},
        {'type': 'set_slice_pivot', 'name': 'hitbox:body', 'x': 1, 'y': 1},
    ])))
    root = tmp_path / 'pack'
    manifest = run(assets.export_asset_pack([art], str(root), 1, profile))
    entry = json.loads(Path(manifest).read_text())['assets'][Path(art).stem]
    assert entry['hitboxes'][0]['pivot'] == {'x': 1, 'y': 1}
    assert json.loads((root / entry['data']).read_text())['meta']['frameTags'][0]['name'] == 'idle'
    assert (root / entry['image']).is_file()
    run(assets.save_style_profile(profile, assets.Style(palette=['#00FF00'], padding=2), overwrite=True))
    report = json.loads(run(assets.validate_sprite_style(art, profile)))
    assert {issue['rule'] for issue in report['issues']} == {'palette', 'padding'}
    with pytest.raises(ValueError, match='violates style'):
        run(assets.export_asset_pack([art], str(tmp_path / 'rejected'), profile_filename=profile))
    assert not (tmp_path / 'rejected').exists()


def test_reference_conversion(tmp_path):
    source = str(tmp_path / 'source.png')
    image = Image.new('RGBA', (7, 7), 'white')
    image.paste('red', (1, 1, 6, 6))
    image.putpixel((3, 3), (255, 255, 255, 255))
    image.save(source)
    cut = str(tmp_path / 'cut.png')
    run(reference.remove_background(source, cut, '#ffffff'))
    with Image.open(cut) as result:
        assert result.getpixel((0, 0))[3] == 0 and result.getpixel((3, 3))[3] == 255
    assert json.loads(run(reference.extract_reference_palette(cut))) == ['#FF0000', '#FFFFFF']
    blue = str(tmp_path / 'blue.png')
    run(reference.match_reference_palette(cut, blue, palette=['#0000ff']))
    with Image.open(blue) as result:
        assert result.getpixel((3, 3)) == (0, 0, 255, 255) and result.getpixel((0, 0))[3] == 0
    large = str(tmp_path / 'large.png')
    run(reference.resize_nearest_neighbor(cut, large, 14, 14))
    with Image.open(large) as result:
        assert result.size == (14, 14) and result.getpixel((2, 2)) == (255, 0, 0, 255)
    converted = str(tmp_path / 'converted.aseprite')
    run(reference.pixelate_image(large, converted, 7, 7, palette=['#00ff00']))
    assert color(converted, 3, 3) == '#00ff00'
    with pytest.raises(FileExistsError):
        run(reference.pixelate_image(large, converted, 7, 7))


def test_exact_nearby_colors_survive_palette_match(tmp_path):
    source, dest = str(tmp_path / 'source.png'), str(tmp_path / 'dest.png')
    image = Image.new('RGBA', (2, 1), (0, 0, 0, 255))
    image.putpixel((1, 0), (1, 1, 1, 180))
    image.save(source)
    run(reference.match_reference_palette(source, dest, palette=['#000000', '#010101']))
    with Image.open(dest) as result:
        assert image.tobytes() == result.tobytes()


def test_cleanup_alpha_and_single_pixel(tmp_path):
    source = str(tmp_path / 'alpha.png')
    dest = str(tmp_path / 'clean.png')
    image = Image.new('RGBA', (5, 5))
    for x, y, a in [(0, 0, 255), (2, 2, 127), (3, 3, 128), (4, 4, 255)]:
        image.putpixel((x, y), (255, 0, 0, a))
    image.save(source)
    run(reference.clean_pixel_art(source, dest, remove_isolated=True))
    with Image.open(dest) as clean:
        assert [clean.getpixel((i, i))[3] for i in range(5)] == [0, 0, 0, 255, 255]


def test_stdio_reports_errors_and_images(art):
    async def exercise():
        # The MCP client passes only a few variables by default; keep ASEPRITE_PATH.
        params = StdioServerParameters(command=sys.executable, args=['-m', 'aseprite_mcp'],
                                       env=dict(os.environ))
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            missing = await client.call_tool('set_layer', {'filename': art, 'layer_name': 'absent'})
            assert missing.isError and 'not found' in missing.content[0].text
            invalid = await client.call_tool('set_frame', {'filename': art, 'frame_index': 8})
            assert invalid.isError
            result = await client.call_tool('animation_contact_sheet', {'filename': art})
            assert not result.isError and result.content[1].mimeType == 'image/png'
            result = await client.call_tool('batch_operations', {'filename': art, 'operations': [{'type': 'add_frame'}]})
            assert not result.isError
    asyncio.run(exercise())
