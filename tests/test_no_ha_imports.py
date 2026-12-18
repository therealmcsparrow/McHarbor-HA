"""Pure-logic modules must stay free of Home Assistant imports.

The list names every such module. A module that does not exist yet is skipped, so the check
switches itself on the day the file appears and nobody has to remember to add it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parents[1] / "custom_components" / "mcharbor"
PURE_MODULES = ("features.py", "filters.py", "tokens.py")


@pytest.mark.parametrize("name", PURE_MODULES)
def test_no_homeassistant_imports(name):
    path = PACKAGE / name
    if not path.exists():
        pytest.skip(f"{name} does not exist yet")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for module in names:
            assert not module.startswith("homeassistant"), f"{name} imports {module}"
