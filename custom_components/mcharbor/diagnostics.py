"""Diagnostics: counts and flags only, with credentials and addresses redacted."""

from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    ASSIST_FOLLOW,
    ASSIST_MODES,
    CONF_API_KEY,
    CONF_APPROVER_TARGETS,
    CONF_ASSIST,
    CONF_CONTAINERS,
    CONF_LABELS,
    CONF_NOTIFY_TARGETS,
    CONF_PHONE_MAP,
    CONF_STACKS,
    CONF_UNLOCK_APPROVE,
    CONF_UNLOCK_INSTALL,
    CONF_URL,
)
from .features import FEATURES, feature_state, supports_on_behalf
from .services import identity_mode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from . import McHarborConfigEntry

REDACTED = "**REDACTED**"
# Secrets and personal data. The phone map holds McHarbor user names, the targets hold the
# names of people's phones, and the filters hold names of stacks, containers and labels.
# Only their counts are shown (see `_settings`).
TO_REDACT = {
    CONF_API_KEY,
    CONF_URL,
    CONF_PHONE_MAP,
    CONF_NOTIFY_TARGETS,
    CONF_APPROVER_TARGETS,
    CONF_STACKS,
    CONF_CONTAINERS,
    CONF_LABELS,
}

# Every pattern below is anchored on a fixed shape with bounded repeats (one scheme is at
# most 32 characters, one group at most 4), so a match attempt costs a constant number
# of steps at each start position and the whole scan is linear in the input.

# scheme://user:pw@host: the userinfo ends at the LAST "@" of the authority, which is how
# URL parsers split it, so a password that holds "@" is removed whole.
_URL_CREDENTIALS = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]{0,31}://)[^\s/?#]*@")

_OCTET = r"(?:0[xX][0-9A-Fa-f]{1,2}|[0-9]{1,4})"  # decimal (leading zeros ok) or 0x..
_V4 = rf"{_OCTET}(?:\.{_OCTET}){{3}}"
_V6 = rf"(?:[0-9A-Fa-f]{{0,4}}:){{2,7}}(?:{_V4}(?![0-9])|[0-9A-Fa-f]{{0,4}})"
# Candidates only; each one is validated below, so versions ("0.14.2", "2026.11.0") and
# timestamps ("10:00:00") stay untouched. The IPv4 branch has no word-boundary
# requirement on its left, so "host:10.0.0.5" and "cafe:10.0.0.5" are found.
_V4_TAIL = rf"(?<![0-9.]){_V4}(?![0-9]|\.[0-9])"
_ADDRESS = re.compile(rf"(?P<v6>{_V6})|(?P<v4>{_V4_TAIL})")
# Same IPv4 branch alone, for a v6 candidate that turned out to be labels plus an IPv4.
_V4_ONLY = re.compile(rf"(?P<v4>{_V4_TAIL})")


def _octet(part: str) -> int:
    return int(part, 16) if part[:2] in ("0x", "0X") else int(part, 10)


def _canonical_v4(text: str) -> str | None:
    """Dotted-quad form of an IPv4 literal (leading zeros and 0x parts allowed), or None."""
    parts = text.split(".")
    if len(parts) != 4:
        return None
    try:
        values = [_octet(p) for p in parts]
    except ValueError:
        return None
    if any(v > 255 for v in values):
        return None
    return ".".join(map(str, values))


def _is_v6(text: str) -> bool:
    if "." in text:  # embedded IPv4 tail, e.g. ::ffff:10.0.0.5
        head, _, tail = text.rpartition(":")
        canonical = _canonical_v4(tail)
        if canonical is None:
            return False
        text = f"{head}:{canonical}"
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return False
    return True


def _replace_candidate(match: re.Match[str]) -> str:
    original = match.group()
    if match.group("v4") is not None:
        return REDACTED if _canonical_v4(original) is not None else original
    # "host:fe80::1" matches with the label's colon in front; it is not part of the address.
    lead = ":" if original.startswith(":") and not original.startswith("::") else ""
    text = original[len(lead) :]
    if _is_v6(text):
        return lead + REDACTED
    # A trailing ":port" (or other tail) may have been swallowed: shrink group by group.
    head = text
    for _ in range(8):
        head, sep, _ = head.rpartition(":")
        if not sep:
            break
        if _is_v6(head):
            return f"{lead}{REDACTED}:{text[len(head) + 1 :]}"
    # Not an IPv6 address: "a:b:10.0.0.5" is labels followed by an IPv4. The candidate is
    # at most a few dozen characters, so this search stays constant-cost per candidate.
    return _V4_ONLY.sub(_replace_candidate, original)


def redact_strings(text: str) -> str:
    """Strip URL credentials and replace IPv4/IPv6 literals in one string."""
    text = _URL_CREDENTIALS.sub(r"\g<scheme>", text)
    return _ADDRESS.sub(_replace_candidate, text)


def _walk(value: Any) -> Any:
    if isinstance(value, str):
        return redact_strings(value)
    if isinstance(value, dict):
        return {
            (redact_strings(key) if isinstance(key, str) else key): _walk(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_walk(item) for item in value]
    return value


def _count(value: Any) -> int:
    """How many non-blank strings a list option holds (never the strings)."""
    if not isinstance(value, (list, tuple)):
        return 0
    return sum(1 for item in value if isinstance(item, str) and item.strip())


def _flag(options: Mapping[str, Any], key: str) -> bool:
    value = options.get(key, True)
    return value if isinstance(value, bool) else True


def _settings(entry: McHarborConfigEntry) -> dict[str, Any]:
    """The settings of this release as flags and counts, read the way the code reads them.

    The phone map, the notify targets and the open buttons are shown as numbers only: the
    map holds McHarbor user names, the targets name people's phones, and a button is a
    secret. The token store itself is never read, only its size.
    """
    data = entry.runtime_data
    options = entry.options
    phone_map = options.get(CONF_PHONE_MAP)
    mapped = (
        sum(1 for v in phone_map.values() if isinstance(v, str) and v.strip())
        if isinstance(phone_map, dict)
        else 0
    )
    assist = options.get(CONF_ASSIST, ASSIST_FOLLOW)
    return {
        "kind": data.permissions.kind,
        "approval_identity": identity_mode(options),
        "on_behalf_supported": supports_on_behalf(data.permissions),
        "assist": assist if assist in ASSIST_MODES else ASSIST_FOLLOW,
        "unlock_approve": _flag(options, CONF_UNLOCK_APPROVE),
        "unlock_install": _flag(options, CONF_UNLOCK_INSTALL),
        "notify_targets": _count(options.get(CONF_NOTIFY_TARGETS)),
        "approver_targets": _count(options.get(CONF_APPROVER_TARGETS)),
        "phone_map": mapped,
        "open_buttons": len(data.notify.tokens) if data.notify is not None else 0,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: McHarborConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics. Never names stacks, containers or hosts."""
    data = entry.runtime_data

    environments: dict[str, Any] = {}
    for env_id, coordinator in data.environments.items():
        snapshot = coordinator.data
        environments[env_id] = {
            "connected": snapshot.environment.connected if snapshot else None,
            "stream_connected": coordinator.stream_connected,
            "containers": len(snapshot.containers) if snapshot else 0,
            "stacks": len(snapshot.stacks) if snapshot else 0,
            "last_update_success": coordinator.last_update_success,
        }

    alerts = data.alerts
    perms = data.permissions
    scoped = set().union(*perms.environments.values()) if perms.environments else set()
    diagnostics = {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "mcharbor": {
            "version": data.version,
            "tier": data.tier,
            "verdict": str(data.verdict),
            "wildcard": perms.wildcard,
            "permissions": sorted(perms.permissions),
            "environment_permissions": sorted(scoped),
            "features": {
                f.key: str(feature_state(f.key, perms, entry.options).state) for f in FEATURES
            },
            "settings": _settings(entry),
            "environments": environments,
            "alerts": {
                "present": alerts is not None,
                "last_update_success": alerts.last_update_success if alerts else None,
                "firing": len(alerts.data) if alerts is not None and alerts.data else 0,
            },
            "approvals": {"tracked": data.approvals.tracked_count},
        },
    }
    return _walk(diagnostics)
