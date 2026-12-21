"""Feature table: states, defaults and the allowed permission list."""

from __future__ import annotations

import pytest

from custom_components.mcharbor import features, policy
from custom_components.mcharbor.api.models import Permissions
from custom_components.mcharbor.features import (
    Feature,
    FeatureState,
    allowed_permissions,
    evaluate,
    feature_state,
    supports_on_behalf,
    unused_permissions,
)

CORE = {"environments.view", "containers.view", "stacks.view", "events.view"}

EXPECTED_ALLOWED = {
    "environments.view",
    "containers.view",
    "containers.manage",
    "stacks.view",
    "stacks.manage",
    "events.view",
    "alerts.view",
    "account.self.manage",
    "host.view",
    "updates.view",
    "backups.view",
    "approvals.view",
    "approvals.decide",
    "alerts.acknowledge",
    "approvals.run",
}

ON_BY_DEFAULT = {
    "core",
    "host",
    "updates",
    "stack_control",
    "container_control",
    "follow_through",
    "health",
    "backups",
    "maintenance",
    "alerts",
    "approvals",
}
OFF_BY_DEFAULT = {"alert_ack", "approve", "notify_updates", "notify_alerts", "notify_approvals"}


def _perms(perms=CORE, kind="user", features=frozenset(), environments=None) -> Permissions:
    return Permissions(
        permissions=frozenset(perms),
        wildcard=False,
        environments={k: frozenset(v) for k, v in (environments or {}).items()},
        kind=kind,
        features=frozenset(features),
    )


def _on(*keys: str) -> dict:
    return {"features": dict.fromkeys(keys, True)}


def test_allowed_is_exactly_15():
    assert allowed_permissions() == frozenset(EXPECTED_ALLOWED)
    assert len(allowed_permissions()) == 15


@pytest.mark.parametrize("perm", ["approvals.run", "account.self.manage"])
def test_follow_through_accepts_either_permission(perm):
    result = feature_state("follow_through", _perms(CORE | {perm}), {})
    assert result.state is FeatureState.ON
    assert result.missing == frozenset()
    assert features.holds_follow_through(_perms(CORE | {perm}))


def test_follow_through_missing_without_either():
    result = feature_state("follow_through", _perms(CORE), {})
    assert result.state is FeatureState.MISSING
    assert result.missing == frozenset({"approvals.run", "account.self.manage"})
    # Either one is enough, so the status says "one of", not both.
    assert result.any_of
    assert not features.holds_follow_through(_perms(CORE))


def test_missing_with_every_permission_needed_is_not_any_of():
    result = feature_state("backups", _perms(CORE), {})
    assert result.state is FeatureState.MISSING
    assert not result.any_of


def test_follow_through_with_both_uses_neither_unused():
    perms = _perms(CORE | {"approvals.run", "account.self.manage"})
    assert unused_permissions(perms, {}) == {}


@pytest.mark.parametrize(
    "perm", ["backups.manage", "environments.maintenance", "alerts.manage", "scans.view"]
)
def test_too_broad_unchanged(perm):
    assert perm not in allowed_permissions()
    assert policy.is_over_broad(_perms(CORE | {perm}))


def test_new_permissions_are_not_too_broad():
    assert not policy.is_over_broad(_perms(EXPECTED_ALLOWED))


def test_policy_allowed_comes_from_the_table():
    assert policy.ALLOWED_PERMISSIONS == allowed_permissions()


def test_table_keys_are_unique():
    keys = [f.key for f in features.FEATURES]
    assert len(keys) == len(set(keys))
    assert set(keys) == ON_BY_DEFAULT | OFF_BY_DEFAULT


def test_approve_needs_service_account():
    perms = _perms(CORE | {"approvals.view", "approvals.decide"}, kind="user")
    result = feature_state("approve", perms, _on("approve"))
    assert result.state is FeatureState.NEEDS_SERVICE_ACCOUNT


def test_approve_on_for_service_account_with_decide():
    perms = _perms(CORE | {"approvals.decide"}, kind="service")
    assert feature_state("approve", perms, _on("approve")).state is FeatureState.ON


def test_approve_without_decide_is_missing():
    perms = _perms(CORE | {"approvals.view"}, kind="service")
    result = feature_state("approve", perms, _on("approve"))
    assert result.state is FeatureState.MISSING
    assert result.missing == frozenset({"approvals.decide"})


def test_alert_ack_missing_permission():
    perms = _perms(CORE | {"alerts.view"})
    result = feature_state("alert_ack", perms, _on("alert_ack"))
    assert result.state is FeatureState.MISSING
    assert result.missing == frozenset({"alerts.acknowledge"})


def test_alert_ack_needs_no_capability_flag():
    perms = _perms(CORE | {"alerts.view", "alerts.acknowledge"})
    assert feature_state("alert_ack", perms, _on("alert_ack")).state is FeatureState.ON


def test_write_missing_degrades_to_read_only():
    result = feature_state("stack_control", _perms(CORE), {})
    assert result.state is FeatureState.ON
    assert result.missing == frozenset({"stacks.manage"})
    full = feature_state("stack_control", _perms(CORE | {"stacks.manage"}), {})
    assert full.state is FeatureState.ON
    assert full.missing == frozenset()


def test_read_missing_is_missing():
    result = feature_state("backups", _perms(CORE), {})
    assert result.state is FeatureState.MISSING
    assert result.missing == frozenset({"backups.view"})


def test_read_any_accepts_either_permission():
    only_decide = _perms(CORE | {"approvals.decide"})
    only_view = _perms(CORE | {"approvals.view"})
    assert feature_state("approvals", only_decide, {}).state is FeatureState.ON
    assert feature_state("approvals", only_view, {}).state is FeatureState.ON
    assert feature_state("approvals", _perms(CORE), {}).state is FeatureState.MISSING


def test_environment_scoped_permission_counts():
    perms = _perms(CORE, environments={"e1": {"host.view"}})
    assert feature_state("host", perms, {}).state is FeatureState.ON


def test_defaults_match_table():
    everything = _perms(CORE | EXPECTED_ALLOWED, kind="service")
    for key in ON_BY_DEFAULT:
        assert feature_state(key, everything, {}).state is FeatureState.ON, key
    for key in OFF_BY_DEFAULT:
        assert feature_state(key, everything, {}).state is FeatureState.OFF_BY_USER, key


def test_option_overrides_default():
    everything = _perms(CORE | EXPECTED_ALLOWED, kind="service")
    off = feature_state("backups", everything, {"features": {"backups": False}})
    assert off.state is FeatureState.OFF_BY_USER
    assert feature_state("approve", everything, _on("approve")).state is FeatureState.ON


def test_core_cannot_be_toggled_off():
    result = feature_state("core", _perms(), {"features": {"core": False}})
    assert result.state is FeatureState.ON


def test_core_missing_required_permission():
    result = feature_state("core", _perms(CORE - {"stacks.view"}), {})
    assert result.state is FeatureState.MISSING
    assert result.missing == frozenset({"stacks.view"})


def test_notify_follows_its_base_feature():
    perms = _perms(CORE | {"updates.view"})
    with_targets = {**_on("notify_updates"), "notify_targets": ["notify.mobile_app_pixel"]}
    assert feature_state("notify_updates", perms, with_targets).state is FeatureState.ON
    base_off = {"features": {"notify_updates": True, "updates": False}}
    assert feature_state("notify_updates", perms, base_off).state is FeatureState.OFF_BY_USER
    no_perm = feature_state("notify_updates", _perms(CORE), _on("notify_updates"))
    assert no_perm.state is FeatureState.MISSING
    assert no_perm.missing == frozenset({"updates.view"})


NOTIFY_ROWS = {
    # feature: (targets option it needs, permission of its base feature)
    "notify_updates": ("notify_targets", "updates.view"),
    "notify_alerts": ("notify_targets", "alerts.view"),
    "notify_approvals": ("approver_targets", "approvals.view"),
}


@pytest.mark.parametrize("key", sorted(NOTIFY_ROWS))
def test_notify_features_need_targets(key):
    option, perm = NOTIFY_ROWS[key]
    other = "approver_targets" if option == "notify_targets" else "notify_targets"
    perms = _perms(CORE | {perm})
    target = ["notify.mobile_app_pixel"]

    def state(**extra):
        return feature_state(key, perms, {**_on(key), **extra}).state

    assert state() is FeatureState.NEEDS_TARGETS
    assert state(**{option: []}) is FeatureState.NEEDS_TARGETS
    assert state(**{option: [" "]}) is FeatureState.NEEDS_TARGETS
    assert state(**{option: "notify.mobile_app_pixel"}) is FeatureState.NEEDS_TARGETS
    assert state(**{other: target}) is FeatureState.NEEDS_TARGETS  # the other list does not count
    assert state(**{option: target}) is FeatureState.ON
    assert key not in features.entity_features(perms, _on(key))
    assert key in features.entity_features(perms, {**_on(key), option: target})


def test_needs_newer_mcharbor_when_capability_absent():
    row = Feature(key="x", needs_capability="thing.new", default=True)
    assert evaluate(row, _perms(), {}).state is FeatureState.NEEDS_NEWER_MCHARBOR
    assert evaluate(row, _perms(features={"thing.new"}), {}).state is FeatureState.ON


def test_unknown_feature_key_raises():
    with pytest.raises(KeyError):
        feature_state("nope", _perms(), {})


def test_unused_empty_for_todays_install():
    perms = _perms(CORE | {"stacks.manage", "host.view", "alerts.view"})
    assert unused_permissions(perms, {}) == {}


def test_unused_approvals_decide_is_used_by_deny_when_approve_off():
    perms = _perms(CORE | {"approvals.view", "approvals.decide"}, kind="service")
    assert unused_permissions(perms, {}) == {}
    assert unused_permissions(perms, _on("approve")) == {}


def test_unused_approvals_decide_when_nothing_can_decide():
    perms = _perms(CORE | {"approvals.view", "approvals.decide"}, kind="service")
    off = {"features": {"approvals": False, "approve": False}}
    assert "approvals.decide" in unused_permissions(perms, off)


def test_unused_decide_alone_is_used_by_approvals_read():
    perms = _perms(CORE | {"approvals.decide"}, kind="service")
    assert unused_permissions(perms, {}) == {}


def test_unused_when_feature_switched_off():
    perms = _perms(CORE | {"backups.view"})
    assert unused_permissions(perms, {"features": {"backups": False}}) == {
        "backups.view": "backups"
    }


def test_unused_sees_environment_scoped_permissions():
    perms = _perms(CORE, environments={"e1": {"alerts.acknowledge"}})
    assert unused_permissions(perms, {}) == {"alerts.acknowledge": "alert_ack"}


def test_unused_ignores_permissions_outside_the_allowed_list():
    perms = _perms(CORE | {"backups.manage"})
    assert unused_permissions(perms, {}) == {}


def test_supports_on_behalf():
    assert supports_on_behalf(_perms(features={"approvals.on_behalf"})) is True
    assert supports_on_behalf(_perms()) is False
