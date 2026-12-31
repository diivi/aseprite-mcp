"""Tools run off the event loop, one at a time per file (issue #38). No Aseprite needed."""
import asyncio
import gc
import inspect
import os
import time

import pytest

from aseprite_mcp import mcp
from aseprite_mcp.core.offload import _locks, _paths, off_loop
from aseprite_mcp.tools import canvas

SLOW = 0.3


def tool(log):
    async def edit(filename: str, output_filename: str = "", fail: bool = False) -> str:
        log.append(("start", filename))
        time.sleep(SLOW)
        log.append(("end", filename))
        if fail:
            raise ValueError("boom")
        return filename
    return off_loop(edit)


def timed(coro):
    start = time.monotonic()
    return asyncio.run(coro), time.monotonic() - start


def test_the_event_loop_stays_free_during_a_call():
    async def main():
        call = asyncio.create_task(tool([])("a.aseprite"))
        ticks = 0
        while not call.done():
            await asyncio.sleep(0.01)
            ticks += 1
        return ticks
    ticks, _ = timed(main())
    assert ticks > 5


def test_different_files_run_side_by_side():
    async def main():
        edit = tool([])
        return await asyncio.gather(*(edit(f"{n}.aseprite") for n in "abc"))
    result, took = timed(main())
    assert result == ["a.aseprite", "b.aseprite", "c.aseprite"]
    assert took < SLOW * 2


@pytest.mark.parametrize("first, second", [
    (("a.aseprite",), ("./a.aseprite",)),
    (("a.aseprite",), ("A.aseprite",)),
    (("a.aseprite", "b.png"), ("b.png", "a.aseprite")),
])
def test_one_file_is_never_edited_twice_at_once(first, second):
    log = []

    async def main():
        edit = tool(log)
        await asyncio.wait_for(asyncio.gather(edit(*first), edit(*second)), 10)
    timed(main())
    assert [kind for kind, _ in log] == ["start", "end", "start", "end"]


def test_a_cancelled_call_keeps_its_file_until_it_has_finished():
    log = []

    async def main():
        edit = tool(log)
        call = asyncio.create_task(edit("a.aseprite"))
        await asyncio.sleep(SLOW / 3)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await edit("a.aseprite")
    timed(main())
    assert [kind for kind, _ in log] == ["start", "end", "start", "end"]


def test_a_failing_call_lets_go_of_its_file():
    async def main():
        edit = tool([])
        with pytest.raises(ValueError):
            await edit("a.aseprite", fail=True)
        return await asyncio.wait_for(edit("a.aseprite"), 5)
    assert timed(main())[0] == "a.aseprite"
    gc.collect()
    assert not _locks, "locks do not pile up"


def test_registered_tools_keep_their_name_schema_and_docs():
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    made = tools["create_canvas"]
    assert set(made.inputSchema["properties"]) == set(inspect.signature(canvas.create_canvas).parameters)
    assert made.description.startswith(canvas.create_canvas.__doc__.strip().splitlines()[0])


def test_a_slow_call_does_not_hold_up_the_server(tmp_path, monkeypatch):
    """Through the server itself: listing tools answers while Aseprite is busy."""
    if os.name == "nt":
        pytest.skip("uses a /bin/sh script")
    fake = tmp_path / "fake-aseprite"
    fake.write_text("#!/bin/sh\nsleep 1\necho OK\n")
    fake.chmod(0o755)
    monkeypatch.setenv("ASEPRITE_PATH", str(fake))

    async def main():
        call = asyncio.create_task(mcp.call_tool("run_lua_script", {"script": "print(1)"}))
        await asyncio.sleep(0.2)
        start = time.monotonic()
        await mcp.list_tools()
        waited = time.monotonic() - start
        assert not call.done()
        await call
        return waited
    assert timed(main())[0] < 0.5


def test_a_list_of_files_locks_each_of_them():
    assert len(_paths({"filenames": ["a.aseprite", "b.aseprite"], "output_directory": "out", "label": "a"})) == 3


def test_palette_match_locks_the_reference_image():
    args = {"filename": "hero.png", "output_filename": "variant.png"}
    assert _paths({**args, "reference": "./palette.png"}) == _paths(
        {"filenames": ["hero.png", "variant.png", "palette.png"]}
    )
    assert _paths({**args, "reference": "", "palette": ["#AABBCC"]}) == _paths(args)
