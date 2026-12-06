"""The setup texts must warn about the manage permissions, in both string files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

BASE = Path(__file__).parents[1] / "custom_components" / "mcharbor"


def _load(name: str) -> dict:
    return json.loads((BASE / name).read_text(encoding="utf-8"))


def test_strings_and_english_translation_are_identical():
    assert _load("strings.json") == _load("translations/en.json")


@pytest.mark.parametrize("name", ["strings.json", "translations/en.json"])
@pytest.mark.parametrize("step", ["user", "reauth_confirm"])
def test_key_steps_warn_about_manage_permissions(name, step):
    text = _load(name)["config"]["step"][step]["description"]
    assert "{required}" in text
    assert "containers.manage" in text
    assert "stacks.manage" in text
    assert "exec" in text
    assert "view permissions" in text
    assert "nothing more" not in text.lower()
