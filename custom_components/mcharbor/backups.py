"""Container backup runs of one environment (feature `backups`, read only)."""

from __future__ import annotations

from collections.abc import Iterable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api.client import McHarborClient
from .api.models import BackupRun, Container
from .const import BACKUP_POLL_INTERVAL, DOMAIN
from .polling import FeatureCoordinator

OPERATION_BACKUP = "backup"
STATUS_SUCCESS = "success"
# McHarbor writes "failure"; "failed" is accepted too in case the word differs between versions.
STATUS_FAILED = frozenset({"failure", "failed"})


def runs_of(runs: Iterable[BackupRun], container: Container) -> list[BackupRun]:
    """The runs of one container: by id, or by name for a container McHarbor recreated."""
    return [
        r
        for r in runs
        if r.container_id == container.id
        or (r.container_name is not None and r.container_name == container.name)
    ]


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
