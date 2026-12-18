"""Key-scope policy and server version gate (pure logic, no Home Assistant imports)."""

from __future__ import annotations

from enum import StrEnum

from .api.models import Permissions, parse_version
from .const import (
    MIN_MCHARBOR_VERSION,
    REQUIRED_PERMISSIONS,
    WARN_TIERS,
)
from .features import allowed_permissions

# Permissions the key may hold (key-scope policy), derived from the feature table.
ALLOWED_PERMISSIONS: frozenset[str] = allowed_permissions()


class Verdict(StrEnum):
    OK = "ok"
    WARN = "warn"
    REFUSE = "refuse"


def is_over_broad(perms: Permissions) -> bool:
    """True if the key is a wildcard or holds anything outside the allowlist."""
    if perms.wildcard:
        return True
    allowed = ALLOWED_PERMISSIONS
    if not perms.permissions <= allowed:
        return True
    return any(not env_perms <= allowed for env_perms in perms.environments.values())


def key_scope_verdict(perms: Permissions, tier: str | None) -> Verdict:
    """Narrow key -> OK; over-broad -> WARN on lenient tiers, REFUSE otherwise."""
    if not is_over_broad(perms):
        return Verdict.OK
    normalised = tier.lower().strip() if isinstance(tier, str) else None
    if normalised in WARN_TIERS:
        return Verdict.WARN
    return Verdict.REFUSE


def missing_required(perms: Permissions) -> list[str]:
    """Required permissions the key lacks (global or in any environment scope)."""
    return [
        perm
        for perm in REQUIRED_PERMISSIONS
        if not (perms.has(perm) or any(perm in e for e in perms.environments.values()))
    ]


def version_supported(version: str) -> bool:
    """True if the server version parses and is at least MIN_MCHARBOR_VERSION."""
    parsed = parse_version(version)
    return parsed is not None and parsed >= MIN_MCHARBOR_VERSION
