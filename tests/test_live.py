"""Tests for the SSE event listener."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mcharbor.api.client import McHarborClient
from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborAuthError,
    McHarborConnectionError,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import Environment
from custom_components.mcharbor.api.sse import SseEvent
from custom_components.mcharbor.const import (
    DOMAIN,
    FALLBACK_POLL_INTERVAL,
    RESYNC_INTERVAL,
)
from custom_components.mcharbor.coordinator import EnvironmentCoordinator
from custom_components.mcharbor.live import EventListener

CONNECTED = SseEvent("connected", {})
SECRET = "sk-supersecret"
BLOCK = object()


def _script(*steps):
    """stream_events fake: each call plays the next step, then blocks forever.

    A step is a list of SseEvent / Exception items, played in order (exceptions raised).
    """
    calls = iter(steps)
    seen = []

    def stream_events(env_id):
        seen.append(env_id)
        step = next(calls, None)

        async def gen():
            if step is None:
                await asyncio.Event().wait()
            for item in step or ():
                if item is BLOCK:
                    await asyncio.Event().wait()
                if isinstance(item, Exception):
                    raise item
                yield item

        return gen()

    stream_events.seen = seen
    return stream_events


class Harness:
    def __init__(self, hass, steps, coordinator=None):
        self.entry = MockConfigEntry(domain=DOMAIN, data={})
        self.entry.add_to_hass(hass)
        if coordinator is None:
            coordinator = MagicMock()
            coordinator.env_id = "1"
            coordinator.async_request_stacks_refresh = AsyncMock()
        coordinator.config_entry = self.entry
        self.coord = coordinator
        self.client = MagicMock()
        self.client.stream_events = _script(*steps)
        self.sleeps = []
        self.sleep_gate = asyncio.Event()
        self.hass = hass
        self.listener = EventListener(hass, self.client, coordinator)
        self.listener._sleep = self._fake_sleep
        self.reauth = MagicMock()
        self.entry.async_start_reauth = self.reauth

    async def _fake_sleep(self, delay):
        self.sleeps.append(delay)
        await asyncio.sleep(0)

    async def settle(self, n=30):
        for _ in range(n):
            await asyncio.sleep(0)


def _connected_calls(coord):
    return [c.args[0] for c in coord.set_stream_connected.call_args_list]


async def test_connected_switches_to_push_interval(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    client = AsyncMock(spec=McHarborClient)
    coord = EnvironmentCoordinator(
        hass, entry, client, Environment(id="1", name="e", is_active=True, agent_status=None)
    )
    h = Harness(hass, [[CONNECTED, BLOCK]], coordinator=coord)
    assert coord.update_interval == FALLBACK_POLL_INTERVAL
    h.listener.start()
    await h.settle()
    assert coord.stream_connected is True
    assert coord.update_interval == RESYNC_INTERVAL
    await h.listener.stop()


async def test_container_event_patches_and_requests_stacks_refresh(hass):
    ev = SseEvent("container", {"action": "die"})
    h = Harness(hass, [[CONNECTED, ev, BLOCK]])
    h.listener.start()
    await h.settle()
    h.coord.apply_container_event.assert_called_once_with(ev)
    h.coord.async_request_stacks_refresh.assert_awaited_once()
    assert h.client.stream_events.seen == ["1"]
    await h.listener.stop()


async def test_unknown_events_are_ignored(hass):
    h = Harness(hass, [[CONNECTED, SseEvent("image", {}), SseEvent("ping", {})]])
    h.listener.start()
    await h.settle()
    h.coord.apply_container_event.assert_not_called()
    h.coord.async_request_stacks_refresh.assert_not_awaited()
    assert _connected_calls(h.coord) == [True, False]
    await h.listener.stop()


async def test_listener_reconnects_after_close(hass):
    h = Harness(hass, [[], []])
    h.listener.start()
    await h.settle()
    assert h.sleeps == [2.0, 4.0]
    assert len(h.client.stream_events.seen) == 3
    assert _connected_calls(h.coord) == [False, False]
    await h.listener.stop()


async def test_interval_falls_back_between_connects(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    coord = EnvironmentCoordinator(
        hass,
        entry,
        AsyncMock(spec=McHarborClient),
        Environment(id="1", name="e", is_active=True, agent_status=None),
    )
    h = Harness(hass, [[CONNECTED], [CONNECTED]], coordinator=coord)
    seen_intervals = []

    async def sleep(delay):
        seen_intervals.append(coord.update_interval)
        h.sleeps.append(delay)
        await asyncio.sleep(0)

    h.listener._sleep = sleep
    h.listener.start()
    await h.settle()
    assert seen_intervals[:2] == [FALLBACK_POLL_INTERVAL, FALLBACK_POLL_INTERVAL]
    await h.listener.stop()
    await coord.async_shutdown()


async def test_backoff_caps_at_300(hass):
    h = Harness(hass, [[]] * 12)
    h.listener.start()
    await h.settle(200)
    assert h.sleeps[:9] == [2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0, 300.0]
    assert max(h.sleeps) == 300.0
    await h.listener.stop()


async def test_error_event_triggers_reconnect(hass):
    h = Harness(hass, [[CONNECTED, SseEvent("error", {"error": "event stream error"})], []])
    h.listener.start()
    await h.settle()
    assert _connected_calls(h.coord)[:3] == [True, False, False]
    assert h.sleeps[0] == 2.0
    assert len(h.client.stream_events.seen) >= 2
    await h.listener.stop()


async def test_backoff_resets_only_after_connected_frame(hass):
    h = Harness(hass, [[], [], [CONNECTED], []])
    h.listener.start()
    await h.settle()
    # Two immediate closes keep backing off; a connected frame resets to the minimum.
    assert h.sleeps[:4] == [2.0, 4.0, 2.0, 4.0]
    await h.listener.stop()


async def test_immediate_close_never_loops_hot(hass):
    h = Harness(hass, [[]] * 5)
    h.listener.start()
    await h.settle()
    assert h.sleeps[:3] == [2.0, 4.0, 8.0]
    assert len(h.client.stream_events.seen) == len(h.sleeps) + 1
    await h.listener.stop()


@pytest.mark.parametrize(
    "exc",
    [
        McHarborConnectionError("boom"),
        McHarborApiError("boom", 500),
        McHarborPermissionError("boom"),
    ],
)
async def test_known_errors_back_off_and_reconnect(hass, exc):
    h = Harness(hass, [[exc], []])
    h.listener.start()
    await h.settle()
    assert h.sleeps[:2] == [2.0, 4.0]
    assert _connected_calls(h.coord)[0] is False
    h.reauth.assert_not_called()
    await h.listener.stop()


async def test_auth_error_starts_reauth_and_stops(hass):
    h = Harness(hass, [[McHarborAuthError("bad")], [CONNECTED]])
    h.listener.start()
    await h.settle()
    h.reauth.assert_called_once_with(hass)
    assert _connected_calls(h.coord) == [False]
    assert h.sleeps == []
    assert len(h.client.stream_events.seen) == 1
    await h.listener.stop()


async def test_unexpected_exception_logged_by_class_and_loop_continues(hass, caplog):
    h = Harness(hass, [[ValueError(SECRET)], [CONNECTED]])
    with caplog.at_level(logging.DEBUG, logger="custom_components.mcharbor.live"):
        h.listener.start()
        await h.settle()
    assert len(h.client.stream_events.seen) >= 2
    assert _connected_calls(h.coord)[:2] == [False, True]
    assert "ValueError" in caplog.text
    assert SECRET not in caplog.text
    await h.listener.stop()


async def test_failure_logging_levels_and_reconnect_info(hass, caplog):
    h = Harness(
        hass,
        [
            [CONNECTED, McHarborConnectionError(SECRET)],
            [McHarborConnectionError(SECRET)],
            [CONNECTED, BLOCK],
        ],
    )
    with caplog.at_level(logging.DEBUG, logger="custom_components.mcharbor.live"):
        h.listener.start()
        await h.settle()
    assert SECRET not in caplog.text
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    infos = [r for r in caplog.records if r.levelno == logging.INFO]
    debugs = [r for r in caplog.records if r.levelno == logging.DEBUG]
    assert warnings == []
    assert any("McHarborConnectionError" in r.getMessage() for r in debugs)
    assert [r.getMessage() for r in infos] == [
        "Environment 1 stream unavailable",
        "Environment 1 stream restored",
    ]
    await h.listener.stop()


async def test_connect_timeout_counts_as_failure(hass):
    class Hang:
        def __init__(self):
            self.n = 0

        def stream_events(self, env_id):
            self.n += 1
            n = self.n

            async def gen():
                if n == 1:
                    await asyncio.Event().wait()
                yield CONNECTED
                await asyncio.Event().wait()

            return gen()

    h = Harness(hass, [])
    hang = Hang()
    h.client.stream_events = hang.stream_events
    with patch("custom_components.mcharbor.live.SSE_CONNECT_TIMEOUT", 0.01):
        h.listener.start()
        await asyncio.sleep(0.1)
    assert h.sleeps[0] == 2.0
    assert hang.n == 2
    assert _connected_calls(h.coord) == [False, True]
    await h.listener.stop()


async def test_quiet_stream_after_connected_is_not_timed_out(hass):
    h = Harness(hass, [[CONNECTED]])

    async def quiet(env_id):
        yield CONNECTED
        await asyncio.sleep(0.1)

    h.client.stream_events = quiet
    with patch("custom_components.mcharbor.live.SSE_CONNECT_TIMEOUT", 0.01):
        h.listener.start()
        await asyncio.sleep(0.05)
    assert _connected_calls(h.coord) == [True]
    assert h.sleeps == []
    await h.listener.stop()


async def test_stop_cancels_cleanly(hass):
    h = Harness(hass, [[CONNECTED]])
    h.listener.start()
    await h.settle()
    await h.listener.stop()
    assert h.listener._task is None
    await h.listener.stop()  # second call is safe


async def test_stop_before_start_is_safe(hass):
    h = Harness(hass, [])
    await h.listener.stop()
