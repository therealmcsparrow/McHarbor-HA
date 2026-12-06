"""The api package must stay free of Home Assistant imports."""

from __future__ import annotations

import ast
from pathlib import Path

API_DIR = Path(__file__).parents[2] / "custom_components" / "mcharbor" / "api"


def test_api_package_has_no_homeassistant_imports():
    files = list(API_DIR.glob("*.py"))
    assert files, "api package not found"
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert not name.startswith("homeassistant"), f"{path.name} imports {name}"


def test_api_package_is_self_contained():
    """No import may reach above api/ (relative `..x`), so the package can be split out."""
    for path in API_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                dots = "." * node.level
                assert node.level <= 1, f"{path.name} imports above api/: {dots}{node.module}"
                assert not (node.module or "").startswith("custom_components"), (
                    f"{path.name} imports {node.module}"
                )
