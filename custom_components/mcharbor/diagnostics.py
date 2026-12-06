"""Diagnostics: counts and flags only, with credentials and addresses redacted."""

from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_API_KEY, CONF_URL

if TYPE_CHECKING:
    from . import McHarborConfigEntry

REDACTED = "**REDACTED**"
TO_REDACT = {CONF_API_KEY, CONF_URL}

# user:pw@ in front of a host in a URL-like string.
_URL_CREDENTIALS = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*://)[^\s/?#@]*@")
# Runs of characters an IPv4/IPv6 literal is made of; each run is validated below,
# so versions ("0.14.2") and timestamps ("10:00:00") stay untouched.
_ADDRESS_RUN = re.compile(r"[0-9A-Fa-f:.]*[:.][0-9A-Fa-f:.]*")


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _replace_run(match: re.Match[str]) -> str:
    run = match.group()
    stripped = run.rstrip(".")  # sentence punctuation after an address
    tail = run[len(stripped) :]
    if _is_address(stripped):
        return REDACTED + tail
    head, sep, port = stripped.rpartition(":")
    if sep and port.isdigit() and _is_address(head):  # host:port
        return f"{REDACTED}:{port}{tail}"
    return run


def redact_strings(text: str) -> str:
    """Strip URL credentials and replace IPv4/IPv6 literals in one string."""
    text = _URL_CREDENTIALS.sub(r"\g<scheme>", text)
    return _ADDRESS_RUN.sub(_replace_run, text)


def _walk(value: Any) -> Any:
    if isinstance(value, str):
        return redact_strings(value)
    if isinstance(value, dict):
        return {key: _walk(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_walk(item) for item in value]
    return value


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
