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
    """Reject parent-directory traversal in a user-supplied path.

    Returns an error message string when the path contains a `..`
    component or a NUL byte, or None when the path looks safe.

    The check works on path components, so it does not false-positive on
    filenames like `foo..bar.aseprite`. Absolute paths and tilde expansion
    are not rejected here: this function targets traversal only, not
    access scoping.
    """
    if '\0' in path or '..' in path.replace('\\', '/').split('/'):
        return 'Invalid filename: parent directory traversal not allowed'
    return None


def command_timeout() -> float:
    """Seconds an Aseprite run may take, from ASEPRITE_TIMEOUT_SECONDS.

    A missing, non-numeric, non-finite or non-positive value falls back to the
    default.
    """
    try:
        timeout = float(os.getenv('ASEPRITE_TIMEOUT_SECONDS', DEFAULT_TIMEOUT_SECONDS))
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    return timeout if math.isfinite(timeout) and timeout > 0 else DEFAULT_TIMEOUT_SECONDS


class AsepriteCommand:
    """Helper class for running Aseprite commands."""

    @staticmethod
    def run_command(args):
        """Run an Aseprite command with proper error handling.

        The run is killed after ASEPRITE_TIMEOUT_SECONDS (60 by default), so one
        stuck Aseprite process cannot block the server forever. It never reads
        stdin: the server's own stdin is the MCP stdio pipe.

        Args:
            args: List of command arguments

        Returns:
            tuple: (success, output) where success is a boolean and output is
            the command's stdout, or the error text on failure
        """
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
        """Execute a Lua script in Aseprite.

        Args:
            script_content: Lua script code to execute
            filename: Optional sprite to open before the script runs. A
                filename that is not an existing file is an error.

        Returns:
            tuple: (success, output)
        """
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
        """Execute a Lua script and surface in-script errors.

        Scripts signal failure by printing a line starting with "ERROR:"
        (batch-mode scripts cannot affect the process exit code from Lua).

        Returns:
            tuple: (success, output) where output is the error message
            when an ERROR: line was printed, or the raw stdout otherwise.
        """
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
        """Execute a tool's Lua script and surface in-script errors.

        A script that ends with the standard `spr:saveAs(spr.filename)` line
        is saved through a staged file, so a failed run leaves the sprite
        untouched. Inside batch_operations the script is collected as one
        step instead of being run. Raw user Lua (run_lua_script) does not go
        through this helper and is never intercepted.

        Returns:
            tuple: (success, output) where output is the error message
            when an ERROR: line was printed, or the raw stdout otherwise.
        """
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
