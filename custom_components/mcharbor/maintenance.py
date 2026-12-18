"""Maintenance state and windows (feature `maintenance`, read only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api.client import McHarborClient
from .api.models import MaintenanceState, MaintenanceWindow
from .const import DOMAIN, MAINTENANCE_POLL_INTERVAL, MAINTENANCE_WINDOWS_INTERVAL
from .polling import FeatureCoordinator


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

    async def _fetch(self) -> MaintenanceData:
        listed = await self.client.get_maintenance()
        states = {s.environment_id: s for s in listed if s.environment_id in self.env_ids}
        now = dt_util.utcnow()
        if (
            self._windows_at is None
            or self.data is None
            or now - self._windows_at >= MAINTENANCE_WINDOWS_INTERVAL
        ):
            windows = {}
            for env_id in self.env_ids:
                windows[env_id] = await self.client.get_maintenance_windows(env_id)
            self._windows_at = now
        else:
            windows = self.data.windows
        return MaintenanceData(states=states, windows=windows)

    def _empty(self) -> MaintenanceData:
        return MaintenanceData()
