"""Loads tools/compile_messages.py (a script, not a package) for the tests."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools" / "compile_messages.py"


def load_compile_messages():
    if "compile_messages" in sys.modules:
        return sys.modules["compile_messages"]
    spec = importlib.util.spec_from_file_location("compile_messages", TOOL)
    module = importlib.util.module_from_spec(spec)
    sys.modules["compile_messages"] = module
    spec.loader.exec_module(module)  # dataclasses look the module up by name while it runs
    return module
