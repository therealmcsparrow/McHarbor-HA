"""Maintenance state and windows (feature `maintenance`, read only)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api.client import McHarborClient
from .api.errors import McHarborApiError, McHarborError, McHarborPermissionError
from .api.models import MaintenanceState, MaintenanceWindow
from .const import DOMAIN, MAINTENANCE_POLL_INTERVAL, MAINTENANCE_WINDOWS_INTERVAL
from .polling import FeatureCoordinator

_LOGGER = logging.getLogger(__name__)

_HTTP_NOT_FOUND = 404


@dataclass(frozen=True)
class MaintenanceData:
    """Environments in maintenance now, and the windows of each followed environment."""

    # Only environments that are in maintenance, by environment id.
    states: dict[str, MaintenanceState] = field(default_factory=dict)
    windows: dict[str, list[MaintenanceWindow]] = field(default_factory=dict)


class MaintenanceCoordinator(FeatureCoordinator[MaintenanceData]):
    """One request per poll for the state of every environment; windows change rarely and
    are read per environment every 15 minutes."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: McHarborClient,
        env_ids: list[str] | tuple[str, ...],
        entry: ConfigEntry | None = None,
    ) -> None:
        super().__init__(hass, f"{DOMAIN}_maintenance", MAINTENANCE_POLL_INTERVAL, entry)
        self.client = client
        self.env_ids = tuple(env_ids)
        self._windows_at: datetime | None = None
        self._refused: set[str] = set()

    def stopped_for(self, env_id: str) -> bool:
        """True once McHarbor refused this environment's maintenance windows (403 or 404).

        Only that environment stops; the others keep polling. The refusal lasts until the
        entry is reloaded.
        """
        return self.stopped or env_id in self._refused

    async def _fetch(self) -> MaintenanceData:
        listed = await self.client.get_maintenance()
        states = {
            s.environment_id: s
            for s in listed
            if s.environment_id in self.env_ids and s.environment_id not in self._refused
        }
        now = dt_util.utcnow()
        if (
            self._windows_at is None
            or self.data is None
            or now - self._windows_at >= MAINTENANCE_WINDOWS_INTERVAL
        ):
            windows = {}
            for env_id in self.env_ids:
                if env_id in self._refused:
                    continue
                try:
                    windows[env_id] = await self.client.get_maintenance_windows(env_id)
                except McHarborPermissionError as err:
                    self._refuse(env_id, err)
                except McHarborApiError as err:
                    if err.status != _HTTP_NOT_FOUND:
                        raise
                    self._refuse(env_id, err)
            self._windows_at = now
            states = {k: v for k, v in states.items() if k not in self._refused}
            if len(self._refused) >= len(self.env_ids):
                # Nothing left to poll: end it as a refusal of the whole endpoint.
                raise McHarborPermissionError()
        else:
            windows = self.data.windows
        return MaintenanceData(states=states, windows=windows)

    def _refuse(self, env_id: str, err: McHarborError) -> None:
        self._refused.add(env_id)
        _LOGGER.warning(
            "%s: the server refused or does not have the windows of environment %s (%s); "
            "no further requests for it until the integration is reloaded",
            self.name,
            env_id,
            type(err).__name__,
        )

    def _empty(self) -> MaintenanceData:
        return MaintenanceData()
