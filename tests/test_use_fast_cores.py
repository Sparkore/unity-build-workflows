"""scripts/build/use_fast_cores.py -- performance cores for a build on a Windows runner."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build" / "use_fast_cores.py"
spec = importlib.util.spec_from_file_location("use_fast_cores", SCRIPT)
fast = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fast)

EDITOR = r"D:\Unity\6000.7.0f1\Editor"


@pytest.mark.parametrize("path,expected", [
    (EDITOR + r"\Unity.exe", True),
    (EDITOR.lower() + r"\Data\DotNetSdk\dotnet.exe", True),
    ("D:/Unity/6000.7.0f1/Editor/Data/il2cpp/build/deploy/il2cpp.exe", True),
    (r"D:\Unity\6000.7.0f1\EditorOld\Unity.exe", False),
    (r"D:\Unity\6000.6.7f1\Editor\Unity.exe", False),
    (r"C:\Windows\System32\cmd.exe", False),
])
def test_only_the_programs_of_this_editor(path, expected):
    assert fast.is_editor_program(path, EDITOR) is expected


@pytest.mark.skipif(os.name == "nt", reason="Windows runs until it is stopped")
def test_does_nothing_on_other_systems():
    r = subprocess.run([sys.executable, str(SCRIPT), "--editor", "/x/Unity"], capture_output=True, text=True, timeout=30)
    assert (r.returncode, r.stdout) == (0, "")
