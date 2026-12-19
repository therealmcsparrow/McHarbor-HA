"""Shared base of the feature coordinators (health, backups, maintenance)."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api.errors import McHarborApiError, McHarborAuthError, McHarborError, McHarborPermissionError

_LOGGER = logging.getLogger(__name__)

_HTTP_NOT_FOUND = 404


class FeatureCoordinator[T](DataUpdateCoordinator[T]):
    """Polls one read-only feature endpoint.

    A 403 or 404 (the key was edited in McHarbor, or the endpoint is not there) ends the
    polling for good until the entry is reloaded: no further request is made, not even by an
    explicit refresh, and the config entry stays loaded with the last data.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        name: str,
        interval: timedelta,
        entry: ConfigEntry | None = None,
    ) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=name, update_interval=interval)
        self._stopped = False

    @property
    def stopped(self) -> bool:
        """True once the server refused or does not have the endpoint."""
        return self._stopped

    def _stop(self, err: McHarborError) -> None:
        if not self._stopped:
            self._stopped = True
            _LOGGER.warning(
                "%s: the server refused or does not have the endpoint (%s); "
                "no further requests until the integration is reloaded",
                self.name,
                type(err).__name__,
            )
        self.update_interval = None
        self._unschedule_refresh()

    async def _async_update_data(self) -> T:
        if self._stopped:
            return self._empty() if self.data is None else self.data
        try:
            return await self._fetch()
        except McHarborAuthError as err:
            raise ConfigEntryAuthFailed("API key rejected") from err
        except McHarborPermissionError as err:
            self._stop(err)
        except McHarborApiError as err:
            if err.status != _HTTP_NOT_FOUND:
                raise UpdateFailed(f"{self.name} update failed: HTTP {err.status}") from None
            self._stop(err)
        except McHarborError as err:
            raise UpdateFailed(f"{self.name} update failed: {type(err).__name__}") from None
        return self._empty() if self.data is None else self.data

    async def _fetch(self) -> T:
        raise NotImplementedError

    def _empty(self) -> Any:
        raise NotImplementedError
