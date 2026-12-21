"""The setup texts must warn about the manage permissions, in both string files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.mcharbor.features import FEATURES

BASE = Path(__file__).parents[1] / "custom_components" / "mcharbor"


def _load(name: str) -> dict:
    return json.loads((BASE / name).read_text(encoding="utf-8"))


def test_strings_and_english_translation_are_identical():
    assert _load("strings.json") == _load("translations/en.json")


@pytest.mark.parametrize("name", ["strings.json", "translations/en.json"])
def test_assist_option_says_hiding_also_hides_in_the_ui(name):
    options = _load(name)["options"]["step"]
    texts = [
        step["data_description"]["assist"]
        for step in options.values()
        if "assist" in step.get("data_description", {})
    ]
    assert len(texts) == 1
    assert "Home Assistant UI" in texts[0]
    assert "auto-generated dashboards" in texts[0]


@pytest.mark.parametrize("name", ["strings.json", "translations/en.json"])
def test_decide_denied_says_what_to_check_when_no_permission_is_named(name):
    text = _load(name)["exceptions"]["decide_denied"]["message"]
    assert "{" not in text  # no permission name is known here
    assert "McHarbor API key" in text
    assert "McHarbor user mapped to your Home Assistant user" in text
    assert "approver permission" in text
    assert "this request" in text


@pytest.mark.parametrize("name", ["strings.json", "translations/en.json"])
def test_features_step_has_a_label_for_every_feature_and_status(name):
    strings = _load(name)
    labels = strings["options"]["step"]["features"]["data"]
    for feature in FEATURES:
        assert labels.get(f"feature_{feature.key}"), feature.key
    status = strings["selector"]["feature_status"]["options"]
    assert set(status) == {
        "on",
        "off",
        "on_read_only",
        "waits_for_targets",
        "missing",
        "missing_any",
        "needs_service_account",
        "needs_newer_mcharbor",
    }
    assert "{permissions}" in status["missing"]
    assert "{permissions}" in status["missing_any"]
    assert "{permissions}" in status["on_read_only"]
    assert strings["options"]["error"]["duplicate_phone_map"]
    assert strings["options"]["error"]["unknown_phone"]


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
