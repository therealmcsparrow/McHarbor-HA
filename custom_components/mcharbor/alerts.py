"""Firing alerts: one coordinator per instance, HA events and notifications."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api.client import McHarborClient, normalize_url
from .api.errors import (
    McHarborAuthError,
    McHarborError,
    McHarborPermissionError,
)
from .api.models import AlertEvent
from .approvals import _clean, _escape
from .const import (
    ALERT_POLL_INTERVAL,
    CONF_ALERT_NOTIFICATIONS,
    CONF_URL,
    DEFAULT_ALERT_NOTIFICATIONS,
    DOMAIN,
    EVENT_ALERT,
)

_LOGGER = logging.getLogger(__name__)

ALERTS_ROUTE = "/oncall/alerts"
NOTIFICATION_TITLE = "McHarbor alert"
STATE_FIRING = "firing"
STATE_RESOLVED = "resolved"

_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def notification_id(alert_id: str) -> str:
    """Notification id of an alert; the server-supplied id is reduced to a safe charset."""
    return f"mcharbor_alert_{_ID_UNSAFE.sub('_', alert_id)}"


class AlertsCoordinator(DataUpdateCoordinator[dict[str, AlertEvent]]):
    """Firing alerts of the selected environments, keyed by alert-event id.

    Alerts without an environment (instance-level) are kept: they fire events and
    notifications but belong to no environment sensor.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: McHarborClient,
        env_names: dict[str, str],
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_alerts",
            update_interval=ALERT_POLL_INTERVAL,
        )
        self.client = client
        self._env_names = env_names
        # Set by the first successful fetch; failures never count (no false "resolved").
        self._seeded = False
        self._permission_logged = False
        self._transition_listeners: list[Callable[[AlertEvent, str], None]] = []

    async def _async_update_data(self) -> dict[str, AlertEvent]:
        try:
            rows = await self.client.get_firing_alerts()
        except McHarborAuthError as err:
            raise ConfigEntryAuthFailed("API key rejected") from err
        except McHarborPermissionError as err:
            if not self._permission_logged:
                self._permission_logged = True
                _LOGGER.warning(
                    "Reading alerts was refused (%s); keeping the last alerts", type(err).__name__
                )
            return self.data if self.data is not None else {}
        except McHarborError as err:
            raise UpdateFailed(f"alert update failed: {type(err).__name__}") from None
        self._permission_logged = False

        new = {
            a.id: a
            for a in rows
            if a.id and (a.environment_id is None or a.environment_id in self._env_names)
        }
        if self._seeded and self.data is not None:
            self._announce(self.data, new)
        self._seeded = True
        return new

    # ---- events and notifications -----------------------------------------

    def async_add_transition_listener(
        self, listener: Callable[[AlertEvent, str], None]
    ) -> Callable[[], None]:
        """Call `listener(alert, state)` when an alert starts firing or resolves.

        `state` is STATE_FIRING or STATE_RESOLVED. The first fetch is never announced.
        Returns the function that removes the listener.
        """
        self._transition_listeners.append(listener)

        def remove() -> None:
            if listener in self._transition_listeners:
                self._transition_listeners.remove(listener)

        return remove

    def _announce(self, old: dict[str, AlertEvent], new: dict[str, AlertEvent]) -> None:
        for alert_id, alert in new.items():
            if alert_id not in old:
                self._fire(alert, STATE_FIRING)
                self._transition(alert, STATE_FIRING)
                if self._notifications_on():
                    self._notify(alert)
        for alert_id, alert in old.items():
            if alert_id not in new:
                self._fire(alert, STATE_RESOLVED)
                self._transition(alert, STATE_RESOLVED)
                persistent_notification.async_dismiss(self.hass, notification_id(alert_id))

    def _transition(self, alert: AlertEvent, state: str) -> None:
        for listener in list(self._transition_listeners):
            try:
                listener(alert, state)
            except Exception:  # noqa: BLE001 - one listener must not stop the others
                _LOGGER.exception("An alert listener failed")

    def _notifications_on(self) -> bool:
        assert self.config_entry is not None
        return bool(
            self.config_entry.options.get(CONF_ALERT_NOTIFICATIONS, DEFAULT_ALERT_NOTIFICATIONS)
        )

    def _link(self) -> str:
        assert self.config_entry is not None
        base = normalize_url(self.config_entry.data[CONF_URL])
        return base + ALERTS_ROUTE

    def _environment_name(self, alert: AlertEvent) -> str | None:
        if alert.environment_id is None:
            return None
        return self._env_names.get(alert.environment_id, alert.environment_id)

    def _fire(self, alert: AlertEvent, state: str) -> None:
        self.hass.bus.async_fire(
            EVENT_ALERT,
            {
                "alert_name": alert.alert_name,
                "severity": alert.severity,
                "environment": self._environment_name(alert),
                "subject": alert.subject_name,
                "message": alert.message,
                "state": state,
                "url": self._link(),
            },
        )

    def _notify(self, alert: AlertEvent) -> None:
        lines = [f"**{_escape(_clean(alert.alert_name))}** ({_escape(_clean(alert.severity))})"]
        environment = self._environment_name(alert)
        where = _escape(_clean(alert.subject_name))
        if environment:
            where = f"{where} @ {_escape(_clean(environment))}"
        if where:
            lines.append(where)
        if alert.message:
            lines.append(_escape(_clean(alert.message)))
        lines.append(f"[Open alerts in McHarbor]({self._link()})")
        persistent_notification.async_create(
            self.hass,
            "\n\n".join(lines),
            title=NOTIFICATION_TITLE,
            notification_id=notification_id(alert.id),
        )
