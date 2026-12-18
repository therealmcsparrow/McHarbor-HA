"""Container health and uptime of one environment (feature `health`)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api.client import McHarborClient
from .api.models import HealthRecord
from .const import DOMAIN, HEALTH_DAYS, HEALTH_LIMIT, HEALTH_POLL_INTERVAL
from .polling import FeatureCoordinator


class HealthCoordinator(FeatureCoordinator[dict[str, HealthRecord]]):
    """Health summary of the last 7 days, keyed by container id."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: McHarborClient,
        env_id: str,
        entry: ConfigEntry | None = None,
    ) -> None:
        super().__init__(hass, f"{DOMAIN}_health_{env_id}", HEALTH_POLL_INTERVAL, entry)
        self.client = client
        self.env_id = env_id

    async def _fetch(self) -> dict[str, HealthRecord]:
        rows = await self.client.get_health_summary(
            self.env_id, days=HEALTH_DAYS, limit=HEALTH_LIMIT
        )
        return {r.container_id: r for r in rows if r.container_id}

    def _empty(self) -> dict[str, HealthRecord]:
        return {}
