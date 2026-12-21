"""Feature table: which permissions each feature needs and whether it is on.

Pure logic, no Home Assistant imports. The table is the single source for the list of
permissions the API key may hold (`allowed_permissions`) and for the repair that names held
permissions no feature uses (`unused_permissions`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum

from .api.models import Permissions
from .const import CONF_APPROVER_TARGETS, CONF_FEATURES, CONF_NOTIFY_TARGETS, REQUIRED_PERMISSIONS

# Capability McHarbor announces in `Permissions.features` when it can decide an approval on
# behalf of a named user.
CAPABILITY_ON_BEHALF = "approvals.on_behalf"

# Option key holding the per-feature switches, `{feature key: bool}`. Absent means default.
OPTION_FEATURES = CONF_FEATURES

_NONE: frozenset[str] = frozenset()


class FeatureState(StrEnum):
    ON = "on"
    OFF_BY_USER = "off_by_user"
    MISSING = "missing"
    NEEDS_SERVICE_ACCOUNT = "needs_service_account"
    NEEDS_NEWER_MCHARBOR = "needs_newer_mcharbor"
    # A notify feature that is switched on but has no target to send to yet.
    NEEDS_TARGETS = "needs_targets"


@dataclass(frozen=True)
class FeatureResult:
    """A state plus the permissions behind it.

    For MISSING, `missing` holds the read permissions that would unlock the feature; with
    `any_of`, holding one of them is enough. For ON, it holds the write permissions the key
    lacks: the feature then works read-only.
    """

    state: FeatureState
    missing: frozenset[str] = _NONE
    any_of: bool = False

    @property
    def on(self) -> bool:
        return self.state is FeatureState.ON


@dataclass(frozen=True)
class Feature:
    key: str
    # Permissions needed to show the feature; with read_any, holding one of them is enough.
    read: frozenset[str] = _NONE
    read_any: bool = False
    # Permissions needed to act. Missing ones degrade to read-only when write_optional,
    # otherwise the feature is MISSING.
    write: frozenset[str] = _NONE
    write_optional: bool = False
    needs_service: bool = False
    needs_capability: str | None = None
    default: bool = True
    # False for a feature that cannot be switched off.
    toggle: bool = True
    # Key of a feature this one builds on; it is on only while that one is on.
    requires: str | None = None
    # Option holding a list of notify targets; the feature is on only when it has one.
    needs_targets: str | None = None


def _s(*perms: str) -> frozenset[str]:
    return frozenset(perms)


FEATURES: tuple[Feature, ...] = (
    Feature("core", read=_s(*REQUIRED_PERMISSIONS), toggle=False),
    Feature("host", read=_s("host.view")),
    # Install needs containers.manage or stacks.manage; those belong to the two control
    # features below, so no extra write permission is listed here.
    Feature("updates", read=_s("updates.view")),
    Feature(
        "stack_control", read=_s("stacks.view"), write=_s("stacks.manage"), write_optional=True
    ),
    Feature(
        "container_control",
        read=_s("containers.view"),
        write=_s("containers.manage"),
        write_optional=True,
    ),
    # Running an approved action: the narrow `approvals.run` (McHarbor 2026.12.03 and later)
    # or the older, broader `account.self.manage`; holding one of them is enough.
    Feature("follow_through", read=_s("approvals.run", "account.self.manage"), read_any=True),
    Feature("health", read=_s("containers.view")),
    Feature("backups", read=_s("backups.view")),
    Feature("maintenance", read=_s("environments.view")),
    Feature("alerts", read=_s("alerts.view")),
    Feature("alert_ack", read=_s("alerts.view"), write=_s("alerts.acknowledge"), default=False),
    Feature("approvals", read=_s("approvals.view", "approvals.decide"), read_any=True),
    Feature(
        "approve",
        read=_s("approvals.view", "approvals.decide"),
        read_any=True,
        write=_s("approvals.decide"),
        needs_service=True,
        default=False,
    ),
    Feature(
        "notify_updates", requires="updates", default=False, needs_targets=CONF_NOTIFY_TARGETS
    ),
    Feature(
        "notify_alerts", requires="alerts", default=False, needs_targets=CONF_NOTIFY_TARGETS
    ),
    Feature(
        "notify_approvals",
        requires="approvals",
        default=False,
        needs_targets=CONF_APPROVER_TARGETS,
    ),
)

_BY_KEY: dict[str, Feature] = {f.key: f for f in FEATURES}


def allowed_permissions() -> frozenset[str]:
    """Every permission the key may hold: the union of all read and write sets."""
    allowed: set[str] = set()
    for feature in FEATURES:
        allowed |= feature.read | feature.write
    return frozenset(allowed)


def supports_on_behalf(perms: Permissions) -> bool:
    """True if McHarbor announces that it can decide an approval on behalf of a user."""
    return CAPABILITY_ON_BEHALF in perms.features


def holds_follow_through(perms: Permissions) -> bool:
    """True if the key may run an approved action: it holds any permission the
    `follow_through` row accepts (global scope, as the execute call needs)."""
    return any(perms.has(p) for p in _BY_KEY["follow_through"].read)


def _held(perms: Permissions, perm: str) -> bool:
    """Held globally or in any environment scope."""
    return perms.has(perm) or any(perm in scoped for scoped in perms.environments.values())


def _switched_on(feature: Feature, options: Mapping) -> bool:
    if not feature.toggle:
        return True
    chosen = options.get(OPTION_FEATURES)
    if isinstance(chosen, Mapping) and isinstance(chosen.get(feature.key), bool):
        return chosen[feature.key]
    return feature.default


def _has_targets(options: Mapping, key: str) -> bool:
    """True if the option `key` is a list holding at least one non-blank string."""
    value = options.get(key)
    if not isinstance(value, (list, tuple)):
        return False
    return any(isinstance(item, str) and item.strip() for item in value)


def switched_on(key: str, options: Mapping) -> bool:
    """True if the user's own switch (or the default) has feature `key` on.

    Unlike `feature_state` this ignores permissions and the feature it builds on, so the
    options flow can show the toggle as the user last set it. Raises KeyError for an
    unknown key.
    """
    return _switched_on(_BY_KEY[key], options)


def evaluate(feature: Feature, perms: Permissions, options: Mapping) -> FeatureResult:
    """State of one feature row for this key and these options."""
    if not _switched_on(feature, options):
        return FeatureResult(FeatureState.OFF_BY_USER)
    if feature.requires is not None:
        base = evaluate(_BY_KEY[feature.requires], perms, options)
        if not base.on:
            return base
    if feature.needs_service and perms.kind != "service":
        return FeatureResult(FeatureState.NEEDS_SERVICE_ACCOUNT)
    if feature.needs_capability and feature.needs_capability not in perms.features:
        return FeatureResult(FeatureState.NEEDS_NEWER_MCHARBOR)
    lacking_read = frozenset(p for p in feature.read if not _held(perms, p))
    if feature.read_any:
        if lacking_read == feature.read:
            return FeatureResult(FeatureState.MISSING, lacking_read, any_of=len(lacking_read) > 1)
    elif lacking_read:
        return FeatureResult(FeatureState.MISSING, lacking_read)
    lacking_write = frozenset(p for p in feature.write if not _held(perms, p))
    if lacking_write and not feature.write_optional:
        return FeatureResult(FeatureState.MISSING, lacking_write)
    if feature.needs_targets is not None and not _has_targets(options, feature.needs_targets):
        return FeatureResult(FeatureState.NEEDS_TARGETS)
    return FeatureResult(FeatureState.ON, lacking_write)


def feature_state(key: str, perms: Permissions, options: Mapping) -> FeatureResult:
    """State of the feature `key`; raises KeyError for an unknown key."""
    return evaluate(_BY_KEY[key], perms, options)


def can_act(result: FeatureResult) -> bool:
    """True if the feature is on and the key holds every write permission it needs.

    The one rule for controls: a read-only degrade creates no switches and buttons.
    """
    return result.on and not result.missing


def scoped_permissions(perms: Permissions, env_id: str) -> Permissions:
    """The permissions as they hold in one environment: global ones plus that scope only."""
    scoped = perms.environments.get(env_id)
    return replace(perms, environments={} if scoped is None else {env_id: scoped})


def entity_features(perms: Permissions, options: Mapping) -> frozenset[str]:
    """Keys of the features whose entities are created for this key and these options.

    Platforms call it with the permissions of one environment (`scoped_permissions`), and
    the options flow's count (`filters.estimate`) calls it with the key's permissions, so
    both use one rule:
    - `stack_control` and `container_control` count only when the key can act on them;
    - `updates` counts unless the user switched it off. Without `updates.view` the update
      entities still exist today (their checks report an error), and that stays;
    - every other feature counts when it is on.
    """
    enabled: set[str] = set()
    for feature in FEATURES:
        result = evaluate(feature, perms, options)
        if feature.key in ("stack_control", "container_control"):
            if can_act(result):
                enabled.add(feature.key)
        elif feature.key == "updates":
            if result.state is not FeatureState.OFF_BY_USER:
                enabled.add(feature.key)
        elif result.on:
            enabled.add(feature.key)
    return frozenset(enabled)


def _used_by(feature: Feature, perms: Permissions) -> frozenset[str]:
    """Held permissions an enabled feature actually uses."""
    held_read = frozenset(p for p in feature.read if _held(perms, p))
    if feature.read_any and len(held_read) > 1:
        # Any one of them satisfies the read side; prefer the ones no feature writes with.
        written = frozenset(p for other in FEATURES for p in other.write)
        held_read = (held_read - written) or held_read
    return held_read | frozenset(p for p in feature.write if _held(perms, p))


def _wanted_by(perm: str) -> str:
    """The feature that would use `perm`: the one writing with it, else the first reading it."""
    for feature in FEATURES:
        if perm in feature.write:
            return feature.key
    for feature in FEATURES:
        if perm in feature.read:
            return feature.key
    raise KeyError(perm)


def unused_permissions(perms: Permissions, options: Mapping) -> dict[str, str]:
    """Held allowed permissions that no feature in state ON uses, mapped to the feature
    that would use each."""
    held = set(perms.permissions)
    for scoped in perms.environments.values():
        held |= scoped
    held &= allowed_permissions()
    used: set[str] = set()
    for feature in FEATURES:
        if evaluate(feature, perms, options).on:
            used |= _used_by(feature, perms)
    # Deny needs only `approvals.decide`, so it counts as used while Approvals is on, even
    # with Approve off (Approve then adds the service-account requirement, not the permission).
    if _held(perms, "approvals.decide") and any(
        evaluate(_BY_KEY[key], perms, options).on for key in ("approvals", "approve")
    ):
        used.add("approvals.decide")
    return {perm: _wanted_by(perm) for perm in sorted(held - used)}
