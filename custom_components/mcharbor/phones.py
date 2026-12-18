"""The phones of Home Assistant users, found through the `mobile_app` config entries.

A phone is identified by the id of its `mobile_app` config entry. The notify service name
(`notify.mobile_app_<device name>`) comes from the device name, which the phone's owner can
change, so it only says where to send a notification, never who someone is.
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.core import HomeAssistant
from homeassistant.util import slugify

MOBILE_APP = "mobile_app"


@dataclass(frozen=True)
class Phone:
    entry_id: str
    target: str  # notify.mobile_app_<slug of the device name>
    user_id: str | None


def async_phones(hass: HomeAssistant) -> list[Phone]:
    """Every phone that has a device name."""
    phones: list[Phone] = []
    for entry in hass.config_entries.async_entries(MOBILE_APP):
        name = entry.data.get("device_name")
        if not isinstance(name, str) or not name:
            continue
        user_id = entry.data.get("user_id")
        phones.append(
            Phone(
                entry.entry_id,
                f"notify.mobile_app_{slugify(name)}",
                user_id if isinstance(user_id, str) else None,
            )
        )
    return phones


def phone_ids_by_target(hass: HomeAssistant) -> dict[str, list[str]]:
    """The phones behind each notify target; more than one means the name is shared."""
    found: dict[str, list[str]] = {}
    for phone in async_phones(hass):
        found.setdefault(phone.target, []).append(phone.entry_id)
    return found
