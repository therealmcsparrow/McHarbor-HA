"""The audit event: one `mcharbor_action` per action call, whoever asked and however it ended.

The event carries only the fields below. It never holds the API key, a token or the text
of an error, so it is safe to log or to forward to a notification.
"""

from __future__ import annotations

import re

from homeassistant.core import HomeAssistant

from .const import EVENT_ACTION

_MAX_FIELD = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def clean_text(value: object, limit: int = _MAX_FIELD) -> str | None:
    """One line of text, no control characters, at most `limit` characters; None if empty."""
    if value is None:
        return None
    text = _CONTROL.sub(" ", str(value))
    text = " ".join(text.split())
    if not text:
        return None
    return text[:limit]


def fire_action_event(
    hass: HomeAssistant,
    *,
    action: str,
    source: str,
    entry_id: str | None,
    target: str,
    object: str | None,  # noqa: A002 - the name of the event field
    result: str,
    user_id: str | None,
    user_name: str | None,
    device: str | None = None,
    origin_user_id: str | None = None,
) -> None:
    """Fire the audit event for one call (`result`: done, held, denied or failed)."""
    hass.bus.async_fire(
        EVENT_ACTION,
        {
            "action": action,
            "source": source,
            "entry_id": entry_id,
            "target": clean_text(target),
            "object": clean_text(object),
            "result": result,
            "user_id": user_id,
            "origin_user_id": origin_user_id,
            "user_name": clean_text(user_name),
            "device": clean_text(device),
        },
    )
