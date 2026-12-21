"""Non-ASCII text reaches Aseprite and comes back as UTF-8 in any locale (issue #43).

A child Python runs with an ASCII locale, which fails the way cp1252 does on
Windows, against a shell script standing in for Aseprite.
"""
import json
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="uses /bin/sh scripts")

ROOT = os.path.join(os.path.dirname(__file__), "..")
CHILD = """
import json
from aseprite_mcp.core.commands import AsepriteCommand
ok, out = AsepriteCommand.execute_lua_script('print("\\u2260 \\u00d7")')
print(json.dumps([ok, out]))
"""


def test_script_and_output_are_utf8_in_an_ascii_locale(tmp_path):
    copy = tmp_path / "script.lua"
    fake = tmp_path / "fake-aseprite"
    # args: --batch --script <path>; prints the script back, then one stray byte
    fake.write_text(f'#!/bin/sh\ncp "$3" "{copy}"\ncat "$3"\nprintf "\\377"\n')
    fake.chmod(0o755)
    env = {**os.environ, "ASEPRITE_PATH": str(fake), "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    result = subprocess.run([sys.executable, "-c", CHILD], cwd=ROOT, env=env, capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    ok, out = json.loads(result.stdout)
    assert copy.read_bytes() == 'print("≠ ×")'.encode("utf-8")
    assert ok and out == 'print("≠ ×")\ufffd', "a stray byte is replaced, not an error"
