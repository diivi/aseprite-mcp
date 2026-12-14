"""Render into empty directories: a previous export can never prove success."""
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path

from .commands import AsepriteCommand
from .storage import staged


def render(args, source, *, single=False, metadata=''):
    """The last argument is the --save-as or --sheet path. Return actual filenames."""
    target = Path(args[-1]).absolute()
    try:
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            images = root / 'images'
            images.mkdir()
            command = [*args[:-1], str(images / target.name)]
            if metadata:
                command[command.index('--data') + 1] = str(root / 'data.json')
            ok, out = AsepriteCommand.run_command(command)
            if not ok:
                return False, out
            files = sorted(p for p in images.iterdir() if p.is_file() and p.stat().st_size)
            if not files or (single and len(files) != 1):
                return False, f'Expected {"one" if single else "at least one"} output, got {len(files)}'
            pairs = [(p, target if single else target.parent / p.name) for p in files]
            if metadata:
                pairs.append((root / 'data.json', Path(metadata).absolute()))
            paths = {Path(source).resolve()}
            for src, dst in pairs:
                if not src.is_file() or not src.stat().st_size:
                    return False, f'Missing output: {dst}'
                if dst.resolve() in paths:
                    return False, f'Conflicting output: {dst}'
                paths.add(dst.resolve())
            for src, dst in pairs:
                shutil.copyfile(src, stack.enter_context(staged(dst, overwrite=True)))
            return True, ', '.join(p.name for p in files)
    except (OSError, ValueError) as exc:
        return False, str(exc)
