"""Container backup runs of one environment (feature `backups`, read only)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api.client import McHarborClient
from .api.models import BackupRun
from .const import BACKUP_POLL_INTERVAL, DOMAIN
from .polling import FeatureCoordinator


class BackupsCoordinator(FeatureCoordinator[list[BackupRun]]):
    """The recent backup and restore runs, newest first as the server sends them."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: McHarborClient,
        env_id: str,
        entry: ConfigEntry | None = None,
    ) -> None:
        super().__init__(hass, f"{DOMAIN}_backups_{env_id}", BACKUP_POLL_INTERVAL, entry)
        self.client = client
        self.env_id = env_id

    async def _fetch(self) -> list[BackupRun]:
        return await self.client.get_backup_runs(self.env_id)

    def _empty(self) -> list[BackupRun]:
        return []
