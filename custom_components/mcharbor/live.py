"""SSE listener: keeps one environment's coordinator live, with backoff and polling fallback."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from homeassistant.core import HomeAssistant

from .api.client import McHarborClient
from .api.errors import McHarborAuthError
from .api.sse import SseEvent
from .const import DOMAIN, SSE_BACKOFF_MAX, SSE_BACKOFF_MIN, SSE_CONNECT_TIMEOUT
from .coordinator import EnvironmentCoordinator

_LOGGER = logging.getLogger(__name__)


class EventListener:
    """Consume the event stream of one environment and reconnect with backoff."""

    # staticmethod so an instance does not bind itself as the first argument.
    _sleep = staticmethod(asyncio.sleep)

    def __init__(
        self, hass: HomeAssistant, client: McHarborClient, coordinator: EnvironmentCoordinator
    ) -> None:
        self._hass = hass
        self._client = client
        self._coordinator = coordinator
        self._task: asyncio.Task[None] | None = None
        self._connected = False  # a connected frame was seen and no failure since
        self._announced_down = False  # "unavailable" was logged; "restored" is owed
        self._backoff = SSE_BACKOFF_MIN

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        entry = self._coordinator.config_entry
        self._task = entry.async_create_background_task(
            self._hass, self._run(), f"{DOMAIN}_{self._coordinator.env_id}_sse"
        )

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _run(self) -> None:
        coordinator = self._coordinator
        self._backoff = SSE_BACKOFF_MIN
        while True:
            try:
                await self._session()
                self._note_failure("StreamEnded")
            except asyncio.CancelledError:
                raise
            except McHarborAuthError:
                coordinator.set_stream_connected(False)
                coordinator.config_entry.async_start_reauth(self._hass)
                return
            except Exception as err:  # noqa: BLE001 - the loop must never die silently
                self._note_failure(type(err).__name__)
            coordinator.set_stream_connected(False)
            delay = self._backoff
            self._backoff = min(delay * 2, SSE_BACKOFF_MAX)
            await self._sleep(delay)

    async def _session(self) -> None:
        """Run one stream until it ends, errors or drops."""
        stream = self._client.stream_events(self._coordinator.env_id)
        async with contextlib.aclosing(stream):
            events = aiter(stream)
            if not await self._await_connected(events):
                return
            # Only a connected frame resets the backoff, so an instant close keeps backing off.
            self._backoff = SSE_BACKOFF_MIN
            self._coordinator.set_stream_connected(True)
            self._connected = True
            if self._announced_down:
                self._announced_down = False
                _LOGGER.info("Environment %s stream restored", self._coordinator.env_id)
            async for event in events:
                if event.event == "error":
                    return
                await self._handle(event)

    async def _await_connected(self, events: AsyncIterator[SseEvent]) -> bool:
        # Only this phase is time-limited; a quiet stream after connected is normal.
        async with asyncio.timeout(SSE_CONNECT_TIMEOUT):
            async for event in events:
                if event.event == "connected":
                    return True
                if event.event == "error":
                    return False
        return False

    async def _handle(self, event: SseEvent) -> None:
        if event.event == "container":
            self._coordinator.apply_container_event(event)
            await self._coordinator.async_request_stacks_refresh()

    def _note_failure(self, reason: str) -> None:
        """Info once when a connected stream goes down; everything else is debug.

        Reasons are exception class names only. Recovery is logged once in `_session`.
        """
        env_id = self._coordinator.env_id
        if self._connected:
            self._connected = False
            self._announced_down = True
            _LOGGER.info("Environment %s stream unavailable", env_id)
        _LOGGER.debug("Event stream for environment %s failed (%s), retrying", env_id, reason)
