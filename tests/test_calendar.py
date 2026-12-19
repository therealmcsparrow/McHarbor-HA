"""Tests for the maintenance calendar."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mcharbor.api.errors import McHarborPermissionError
from custom_components.mcharbor.api.models import MaintenanceState, MaintenanceWindow
from custom_components.mcharbor.const import CONF_FEATURES, DOMAIN
from tests._setup import IID, make_client, make_entry, setup

NOW = "2026-12-18T12:45:00Z"
ENTITY = "calendar.local_maintenance"


def _state(**extra) -> MaintenanceState:
    return MaintenanceState.from_api(
        {
            "environmentId": "1",
            "reason": "Disk swap",
            "until": "2026-12-18T14:00:00Z",
            "source": "window",
            "windowId": "w1",
            "startedBy": "admin",
            "startedAt": "2026-12-18T12:00:00Z",
            **extra,
        }
    )


def _window(window_id="w1", **extra) -> MaintenanceWindow:
    return MaintenanceWindow.from_api(
        {
            "id": window_id,
            "environmentId": "1",
            "name": "Patch night",
            "cron": "0 2 * * 0",
            "durationMinutes": 90,
            "reason": "Weekly patching",
            "enabled": True,
            "nextRunAt": "2026-12-20T02:00:00Z",
            **extra,
        }
    )


async def _setup(hass, freezer, states=(), windows=(), **options):
    freezer.move_to(NOW)
    client = make_client()
    client.get_maintenance.return_value = list(states)
    client.get_maintenance_windows.return_value = list(windows)
    entry = make_entry(**options)
    await setup(hass, entry, client)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry, client


async def _events(hass, start="2026-12-18T00:00:00Z", end="2026-12-31T00:00:00Z"):
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": ENTITY, "start_date_time": start, "end_date_time": end},
        blocking=True,
        return_response=True,
    )
    return response[ENTITY]["events"]


def _utc(value: str):
    return dt_util.parse_datetime(value)


async def test_calendar_current_period_and_next_runs(hass, freezer):
    await _setup(
        hass,
        freezer,
        states=[_state()],
        windows=[_window("w1"), _window("w2", name="Off", enabled=False, nextRunAt=None)],
    )
    events = await _events(hass)
    assert len(events) == 2  # the current period and one event per enabled window
    current, window = sorted(events, key=lambda e: e["start"])
    assert _utc(current["start"]) == _utc("2026-12-18T12:00:00Z")
    assert _utc(current["end"]) == _utc("2026-12-18T14:00:00Z")
    assert current["summary"] == "Disk swap"
    assert _utc(window["start"]) == _utc("2026-12-20T02:00:00Z")
    assert _utc(window["end"]) == _utc("2026-12-20T03:30:00Z")
    assert window["summary"] == "Patch night"
    assert window["description"] == "Weekly patching"

    state = hass.states.get(ENTITY)
    assert state.state == "on"  # a period is in progress
    assert state.attributes["message"] == "Disk swap"


async def test_calendar_open_ended_period_starts_when_it_started(hass, freezer):
    await _setup(hass, freezer, states=[_state(until=None, reason="")])
    events = await _events(hass)
    assert len(events) == 1
    start, end = _utc(events[0]["start"]), _utc(events[0]["end"])
    assert start == _utc("2026-12-18T12:00:00Z")  # the period's own start, not now
    assert end == _utc(NOW) + timedelta(hours=1)
    assert events[0]["summary"] == "Maintenance"


async def test_calendar_open_ended_start_is_stable_and_end_follows_now(hass, freezer):
    await _setup(hass, freezer, states=[_state(until=None)])
    first = (await _events(hass))[0]
    freezer.tick(timedelta(minutes=20))
    second = (await _events(hass))[0]
    assert second["start"] == first["start"]
    assert _utc(second["end"]) == _utc(first["end"]) + timedelta(minutes=20)
    assert hass.states.get(ENTITY).state == "on"


async def test_calendar_open_ended_without_started_at_has_a_stable_start(hass, freezer):
    await _setup(hass, freezer, states=[_state(until=None, startedAt=None)])
    first = (await _events(hass))[0]
    freezer.tick(timedelta(minutes=20))
    second = (await _events(hass))[0]
    assert second["start"] == first["start"]
    assert _utc(second["start"]) <= _utc(NOW)
    assert _utc(second["end"]) > _utc(first["end"])


async def test_calendar_start_trigger_fires_once_for_an_open_ended_period(hass, freezer):
    freezer.move_to(NOW)
    started = "2026-12-18T12:50:00Z"  # starts after the automation is set up
    client = make_client()
    client.get_maintenance.return_value = [_state(until=None, startedAt=started)]
    client.get_maintenance_windows.return_value = []
    await setup(hass, make_entry(), client)
    await hass.async_block_till_done(wait_background_tasks=True)
    fired: list[str] = []
    hass.bus.async_listen("test_calendar_start", lambda event: fired.append(event.data["id"]))
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {"platform": "calendar", "event": "start", "entity_id": ENTITY},
                "action": {"event": "test_calendar_start", "event_data": {"id": "x"}},
            }
        },
    )
    await hass.async_block_till_done()
    for _ in range(8):  # two hours, in the 15 minute steps of the trigger's refresh
        freezer.tick(timedelta(minutes=15))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert fired == ["x"]
    # Stop the trigger's own 15 minute refresh timer.
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "all"}, blocking=True
    )
    await hass.async_block_till_done()


async def test_calendar_idle_shows_the_next_window(hass, freezer):
    await _setup(hass, freezer, windows=[_window()])
    state = hass.states.get(ENTITY)
    assert state.state == "off"
    assert state.attributes["message"] == "Patch night"
    assert state.attributes["description"] == "Weekly patching"


async def test_calendar_window_without_next_run_is_skipped(hass, freezer):
    await _setup(hass, freezer, windows=[_window(nextRunAt=None)])
    assert await _events(hass) == []


async def test_calendar_disabled_window_with_next_run_is_skipped(hass, freezer):
    await _setup(hass, freezer, windows=[_window(enabled=False)])
    assert await _events(hass) == []
    assert hass.states.get(ENTITY).state == "off"
    assert hass.states.get(ENTITY).attributes.get("message") is None


async def test_calendar_range_filters_events(hass, freezer):
    await _setup(hass, freezer, states=[_state()], windows=[_window()])
    # Only the current period lies in this range.
    events = await _events(hass, "2026-12-18T00:00:00Z", "2026-12-19T00:00:00Z")
    assert [e["summary"] for e in events] == ["Disk swap"]
    # Only the window lies in this one.
    events = await _events(hass, "2026-12-19T00:00:00Z", "2026-12-21T00:00:00Z")
    assert [e["summary"] for e in events] == ["Patch night"]


async def test_calendar_not_created_when_feature_off(hass, freezer):
    entry, client = await _setup(
        hass, freezer, windows=[_window()], **{CONF_FEATURES: {"maintenance": False}}
    )
    assert hass.states.get(ENTITY) is None
    assert (
        er.async_get(hass).async_get_entity_id("calendar", DOMAIN, f"{IID}_1_maintenance_calendar")
        is None
    )
    client.get_maintenance_windows.assert_not_called()


async def test_calendar_unavailable_after_the_endpoint_refuses(hass, freezer):
    entry, _ = await _setup(hass, freezer, windows=[_window()])
    coordinator = entry.runtime_data.maintenance
    coordinator._stop(McHarborPermissionError())
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "unavailable"
