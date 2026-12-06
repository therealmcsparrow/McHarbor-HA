"""Key-scope policy and version gate."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from custom_components.mcharbor.api.models import Permissions
from custom_components.mcharbor.const import REQUIRED_PERMISSIONS
from custom_components.mcharbor.policy import (
    Verdict,
    is_over_broad,
    key_scope_verdict,
    missing_required,
    version_supported,
)

POLICY_FILE = Path(__file__).parents[1] / "custom_components" / "mcharbor" / "policy.py"

NARROW = frozenset({"environments.view", "containers.view", "stacks.view", "events.view"})


def _perms(perms=NARROW, wildcard=False, environments=None) -> Permissions:
    return Permissions(
        permissions=frozenset(perms),
        wildcard=wildcard,
        environments={k: frozenset(v) for k, v in (environments or {}).items()},
    )


def test_narrow_key_ok_on_commercial():
    p = _perms()
    assert not is_over_broad(p)
    assert key_scope_verdict(p, "commercial") is Verdict.OK


def test_wildcard_refused_on_commercial():
    p = _perms(wildcard=True)
    assert is_over_broad(p)
    assert key_scope_verdict(p, "commercial") is Verdict.REFUSE


def test_extra_perm_in_env_scope_is_over_broad():
    p = _perms(environments={"e1": {"containers.exec"}})
    assert is_over_broad(p)


def test_extra_global_perm_is_over_broad():
    assert is_over_broad(_perms(NARROW | {"containers.exec"}))


@pytest.mark.parametrize("tier", ["homelab", "non_commercial", "unlicensed", " HomeLab "])
def test_over_broad_warn_on_homelab_non_commercial_unlicensed(tier):
    assert key_scope_verdict(_perms(wildcard=True), tier) is Verdict.WARN


@pytest.mark.parametrize(
    "tier", ["commercial", "enterprise", "trial", "nfr", "Enterprise", "weird", "", None]
)
def test_over_broad_refused_on_enterprise_trial_nfr_unknown_none(tier):
    assert key_scope_verdict(_perms(wildcard=True), tier) is Verdict.REFUSE


def test_version_supported():
    assert version_supported("2026.11.0") is True
    assert version_supported("2026.10.9") is False
    assert version_supported("2027.1.0") is True
    assert version_supported("dev") is False


def test_missing_required():
    assert missing_required(_perms()) == []
    assert missing_required(_perms(wildcard=False, perms=set())) == list(REQUIRED_PERMISSIONS)
    p = _perms(perms={"environments.view", "containers.view", "events.view"})
    assert missing_required(p) == ["stacks.view"]
    # Held only in an environment scope still counts.
    p = _perms(perms={"environments.view"}, environments={"e1": set(REQUIRED_PERMISSIONS)})
    assert missing_required(p) == []


def test_policy_has_no_homeassistant_imports():
    tree = ast.parse(POLICY_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            assert not name.startswith("homeassistant"), f"policy.py imports {name}"
