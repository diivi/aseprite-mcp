"""Publish only completed outputs. Staging is on the destination filesystem."""
import os
import stat
import struct
import tempfile
from contextlib import contextmanager
from pathlib import Path


def revision(path: Path):
    try:
        s = path.stat()
    except FileNotFoundError:
        return None
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def sprite_header(path: Path):
    with path.open('rb') as f:
        data = f.read(12)
    if len(data) != 12:
        raise ValueError('Missing sprite header')
    size, magic, frames, width, height = struct.unpack('<I4H', data)
    if magic != 0xA5E0 or size != path.stat().st_size or not min(frames, width, height):
        raise ValueError('Invalid or incomplete Aseprite file')
    return {'width': width, 'height': height, 'frames': frames}


@contextmanager
def staged(filename, overwrite=False):
    dest = Path(filename).absolute()
    if dest.is_symlink():
        raise ValueError(f'Refusing to replace symlink: {dest}')
    before = revision(dest)
    if before and not overwrite:
        raise FileExistsError(f'Output already exists: {dest}')
    if before and not dest.is_file():
        raise ValueError(f'Not a regular file: {dest}')
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='.ase-stage-') as directory:
        new = Path(directory) / ('result' + dest.suffix)
        yield new
        if not new.is_file() or not new.stat().st_size:
            raise ValueError('No output produced')
        if dest.suffix.lower() in ('.ase', '.aseprite'):
            sprite_header(new)
        if before:
            new.chmod(stat.S_IMODE(dest.stat().st_mode))
            if dest.is_symlink() or revision(dest) != before:
                raise ValueError('File changed during operation; refusing to overwrite it')
            os.replace(new, dest)
        else:
            # Atomic no-clobber even if another writer created the file meanwhile.
            os.link(new, dest)


# Selection belongs to this stdio session, not to a temporary Aseprite process.
selections: dict[Path, dict] = {}


def selection(filename):
    return selections.setdefault(Path(filename).resolve(), {})


def reset_selection(filename):
    selections.pop(Path(filename).resolve(), None)
