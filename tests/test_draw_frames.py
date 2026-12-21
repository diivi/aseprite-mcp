"""Many frames from text rows in one call: draw_frames (drawing.py)."""
import json

from conftest import BASE, ok, run

from aseprite_mcp.tools import batch, canvas, drawing, export, pixel_read

LEGEND = {"K": "#1A1C2C", "S": "#F4B41B"}


def rows_of(path, frame, layer, x=0, y=0, w=3, h=2):
    return json.loads(ok(run(pixel_read.read_rows(path, x, y, w, h, frame, layer))))["rows"]


def fresh(name):
    path = f"{BASE}/{name}.aseprite"
    ok(run(canvas.create_canvas(8, 8, path)))
    return path


def test_new_sprite_gets_layer_frames_durations_and_tags():
    path = fresh("frames_new")
    res = ok(run(drawing.draw_frames(path, "blob", [
        {"rows": ["K..", ".S."], "duration": 120, "tag": "walk"},
        {"rows": [".K.", "S.."], "duration": 80, "tag": "walk"},
        {"rows": ["KKK"], "y": 1, "tag": "blink"},
    ], LEGEND)))
    assert "3 frames" in res and "'walk' 1-2" in res and "'blink' 3-3" in res
    assert rows_of(path, 1, "blob") == ["A..", ".B."]
    assert rows_of(path, 2, "blob") == [".A.", "B.."]
    assert rows_of(path, 3, "blob") == ["...", "AAA"]
    out, data = f"{BASE}/frames_new.png", f"{BASE}/frames_new.json"
    ok(run(export.export_spritesheet(path, out, data_filename=data, list_tags=True)))
    sheet = json.load(open(data))
    assert [f["duration"] for f in sheet["frames"]][:2] == [120, 80]
    assert [(t["name"], t["from"], t["to"]) for t in sheet["meta"]["frameTags"]] == [("walk", 0, 1), ("blink", 2, 2)]


def test_appends_after_the_last_frame_and_leaves_the_rest(sprite):
    ok(run(drawing.draw_frames(sprite, "body", [{"rows": ["K"]}, {"rows": ["S"]}], LEGEND, start_frame=2)))
    assert rows_of(sprite, 1, "body", 8, 8, 1, 1) == ["A"], "frame 1 keeps its rectangle"
    assert rows_of(sprite, 3, "body", 0, 0, 1, 1) == ["A"]


def test_rejects_bad_input_before_drawing():
    path = fresh("frames_bad")
    bad = [{"rows": ["K"]}, {"rows": ["KK", "K"]}]
    res = run(drawing.draw_frames(path, "blob", bad, LEGEND))
    assert "Invalid frame 2" in res and "row 2" in res
    assert "needs a 'rows' list" in run(drawing.draw_frames(path, "blob", [{}], LEGEND))
    assert "unknown keys" in run(drawing.draw_frames(path, "blob", [{"rows": ["K"], "ms": 3}], LEGEND))
    assert "start_frame" in run(drawing.draw_frames(path, "blob", [{"rows": ["K"]}], LEGEND, start_frame=5))
    assert "'blob'" not in run(drawing.draw_rows(path, "nope", 1, 0, 0, ["K"], LEGEND)), "nothing was created"


def test_missing_layer_error_names_the_layers(sprite):
    res = run(drawing.draw_rows(sprite, "bdy", 1, 0, 0, ["K"], LEGEND))
    assert "Layer not found: 'bdy'" in res and "'body'" in res


def test_trimmed_sheet_keeps_where_each_frame_sat():
    path = fresh("frames_trim")
    ok(run(drawing.draw_frames(path, "dot", [{"rows": ["KK"], "x": 3, "y": 4}], LEGEND)))
    out, data = f"{BASE}/trim.png", f"{BASE}/trim.json"
    ok(run(export.export_spritesheet(path, out, data_filename=data, trim=True)))
    frame = json.load(open(data))["frames"][0]
    assert frame["trimmed"] and frame["spriteSourceSize"] == {"x": 3, "y": 4, "w": 2, "h": 1}


def test_works_as_a_batch_step():
    path = fresh("frames_batch")
    ok(run(batch.batch_operations(path, [
        {"type": "draw_frames", "layer_name": "blob", "frames": [{"rows": ["K"]}, {"rows": ["S"]}], "legend": LEGEND},
        {"type": "set_tag", "name": "idle", "from_frame": 1, "to_frame": 2},
    ])))
    assert rows_of(path, 2, "blob", 0, 0, 1, 1) == ["A"]
