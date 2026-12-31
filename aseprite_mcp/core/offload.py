"""Run tools off the event loop, one at a time per file (issue #38).

The tools are ``async def`` but block on Aseprite, so running one on the event
loop froze every other call until it finished. Registered tools go through
off_loop() instead: each call runs in a worker thread, and calls that name the
same file or directory queue up, so two edits of one sprite cannot overwrite
each other. Calls on different files run side by side.
"""
import asyncio
import functools
import inspect
import os
import weakref

# Parameters that name something a tool reads or writes.
_PATH_PARAMS = ("filename", "filenames", "directory", "_path")

# Path -> its lock, for as long as a call holds or waits for it.
_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


def _paths(arguments: dict) -> list[str]:
    """The distinct files a call names, sorted so every call locks in the same order."""
    found = set()
    for name, value in arguments.items():
        if name != "reference" and not name.endswith(_PATH_PARAMS):
            continue
        for path in value if isinstance(value, (list, tuple)) else [value]:
            if isinstance(path, str) and path:
                # Folded: macOS and Windows treat Hero.png and hero.png as one file.
                found.add(os.path.realpath(path).casefold())
    return sorted(found)


def off_loop(fn):
    """`fn`, an async tool that blocks, as one that leaves the event loop free."""
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        # A script that names no file may open any; those queue behind each other.
        keys = _paths(signature.bind(*args, **kwargs).arguments) or [f"<{fn.__name__}>"]
        locks = [_locks.setdefault(key, asyncio.Lock()) for key in keys]
        held = []

        def release(_done=None):
            while held:
                held.pop().release()

        try:
            for lock in locks:
                await lock.acquire()
                held.append(lock)
            work = asyncio.ensure_future(asyncio.to_thread(lambda: asyncio.run(fn(*args, **kwargs))))
        except BaseException:
            release()
            raise
        # A cancelled call's Aseprite is still running in its thread, so the
        # files stay locked until that has really finished.
        work.add_done_callback(release)
        return await asyncio.shield(work)

    return wrapper
