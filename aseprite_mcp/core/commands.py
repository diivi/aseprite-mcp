import math
import os
import re
import subprocess
import tempfile
from contextvars import ContextVar
from pathlib import Path

import dotenv

from .storage import staged

dotenv.load_dotenv(dotenv_path=Path(__file__).resolve().parents[2] / '.env')
DEFAULT_TIMEOUT_SECONDS = 60.0
# Only standalone save statements emitted by our own tool templates are rewritten.
_SAVE = re.compile(r'(?m)^[ \t]*spr:saveAs\(spr\.filename\)[ \t]*$')
batch_steps: ContextVar[list[str] | None] = ContextVar('batch_steps', default=None)


def lua_escape(s: str) -> str:
    """Escape a string embedded in a Lua double-quoted string literal."""
    return (s.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
            .replace('\r', '\\r').replace('\0', '\\000'))


def reject_traversal(path: str) -> str | None:
    if '\0' in path or '..' in path.replace('\\', '/').split('/'):
        return 'Invalid filename: parent directory traversal not allowed'
    return None


def command_timeout() -> float:
    try:
        timeout = float(os.getenv('ASEPRITE_TIMEOUT_SECONDS', DEFAULT_TIMEOUT_SECONDS))
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    return timeout if math.isfinite(timeout) and timeout > 0 else DEFAULT_TIMEOUT_SECONDS


class AsepriteCommand:
    @staticmethod
    def run_command(args):
        timeout = command_timeout()
        try:
            result = subprocess.run(
                [os.getenv('ASEPRITE_PATH', 'aseprite'), *args], check=True,
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                stdin=subprocess.DEVNULL, timeout=timeout,
            )
            return True, result.stdout
        except subprocess.CalledProcessError as e:
            return False, e.stderr or e.stdout or str(e)
        except OSError as e:
            return False, str(e)
        except subprocess.TimeoutExpired:
            return False, (f'Aseprite did not finish within {timeout:g}s and was stopped. '
                           'Set ASEPRITE_TIMEOUT_SECONDS to allow longer runs.')

    @staticmethod
    def execute_lua_script(script_content, filename=None):
        with tempfile.NamedTemporaryFile(suffix='.lua', delete=False, mode='w', encoding='utf-8') as tmp:
            tmp.write(script_content)
        try:
            args = ['--batch']
            if filename:
                if not os.path.isfile(filename):
                    return False, f'File {filename} not found'
                args.append(os.path.abspath(filename))
            return AsepriteCommand.run_command([*args, '--script', tmp.name])
        finally:
            os.remove(tmp.name)

    @staticmethod
    def _checked(script, filename):
        success, output = AsepriteCommand.execute_lua_script(script, filename)
        if success:
            for line in output.splitlines():
                if line.startswith('ERROR:'):
                    return False, line[6:]
        return success, output

    @staticmethod
    def write_sprite(script, filename, output_filename, overwrite=False):
        """Redirect the single final save, check Lua errors, then publish atomically."""
        try:
            with staged(output_filename, overwrite) as new:
                path = lua_escape(new.as_posix())
                script, count = _SAVE.subn(lambda _: f'spr:saveAs("{path}")', script)
                if count != 1:
                    raise ValueError('Expected exactly one sprite save')
                ok, result = AsepriteCommand._checked(script, filename)
                if not ok:
                    raise ValueError(result)
            return True, result
        except (OSError, ValueError) as exc:
            return False, str(exc)

    @staticmethod
    def execute_lua_script_checked(script_content, filename=None):
        """Collect only opted-in edits in batch mode. Never intercept raw user Lua."""
        steps = batch_steps.get()
        if steps is not None:
            step, count = _SAVE.subn('', script_content)
            if count != 1 or ':saveAs(' in step:
                return False, 'Not a batchable edit'
            steps.append(step)
            return True, 'OK'
        if filename and _SAVE.search(script_content):
            return AsepriteCommand.write_sprite(script_content, filename, filename, overwrite=True)
        return AsepriteCommand._checked(script_content, filename)
