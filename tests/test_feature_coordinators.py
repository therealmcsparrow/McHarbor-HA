"""Coordinators of the health, backups and maintenance features (spec 4.4)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborConnectionError,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import (
    BackupRun,
    HealthRecord,
    MaintenanceState,
    MaintenanceWindow,
)
from custom_components.mcharbor.const import CONF_FEATURES
from custom_components.mcharbor.maintenance import MaintenanceCoordinator
from tests._setup import NARROW, make_client, make_entry, result, setup

FIXTURES = Path(__file__).parent / "fixtures"
ALL = replace(NARROW, permissions=NARROW.permissions | {"backups.view"})


def _rows(name: str, key: str | None = None) -> list[dict]:
    data = json.loads((FIXTURES / name).read_text("utf-8"))
    return data[key] if key else data


def _client():
    client = make_client()
    client.get_health_summary.return_value = [
        HealthRecord.from_api(d) for d in _rows("health_summary.json", "containers")
    ]
    client.get_backup_runs.return_value = [BackupRun.from_api(d) for d in _rows("backup_runs.json")]
    # The fixture uses env1 and env2; only "1" is followed, so env2 must be dropped.
    first, other = (MaintenanceState.from_api(d) for d in _rows("maintenance.json"))
    client.get_maintenance.return_value = [replace(first, environment_id="1"), other]
    client.get_maintenance_windows.return_value = [
        MaintenanceWindow.from_api(d) for d in _rows("maintenance_windows.json")
    ]
    return client


async def _setup(hass, client, perms=ALL, options=None):
    entry = make_entry()
    entry.add_to_hass(hass)
    if options:
        hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await setup(hass, entry, client, validation=result(perms=perms))
    return entry


async def _tick(hass, freezer, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


async def test_no_backup_requests_without_permission(hass):
    client = _client()
    entry = await _setup(hass, client, perms=NARROW)
    assert entry.runtime_data.backups == {}
    client.get_backup_runs.assert_not_called()
    # The other two features are on with NARROW (containers.view, environments.view).
    assert set(entry.runtime_data.health) == {"1"}
    assert entry.runtime_data.maintenance is not None


async def test_coordinators_only_when_feature_on(hass):
    client = _client()
    off = {CONF_FEATURES: {"health": False, "backups": False, "maintenance": False}}
    entry = await _setup(hass, client, options=off)
    data = entry.runtime_data
    assert data.health == {}
    assert data.backups == {}
    assert data.maintenance is None
    client.get_health_summary.assert_not_called()
    client.get_backup_runs.assert_not_called()
    client.get_maintenance.assert_not_called()
    client.get_maintenance_windows.assert_not_called()


async def test_no_host_coordinator_when_host_feature_off(hass):
    client = _client()
    perms = replace(ALL, permissions=ALL.permissions | {"host.view"})
    entry = await _setup(hass, client, perms=perms, options={CONF_FEATURES: {"host": False}})
    assert entry.runtime_data.hosts == {}
    client.get_host_info.assert_not_called()
    client.get_host_disk.assert_not_called()


async def test_host_coordinator_when_feature_on(hass):
    client = _client()
    perms = replace(ALL, permissions=ALL.permissions | {"host.view"})
    entry = await _setup(hass, client, perms=perms)
    assert set(entry.runtime_data.hosts) == {"1"}


async def test_first_reading_is_loaded(hass):
    client = _client()
    entry = await _setup(hass, client)
    data = entry.runtime_data
    await hass.async_block_till_done()
    assert data.health["1"].data
    assert data.backups["1"].data
    assert set(data.maintenance.data.states) == {"1"}
    assert data.maintenance.data.windows["1"]
    client.get_health_summary.assert_called_with("1", days=7, limit=500)


async def test_intervals(hass, freezer):
    client = _client()
    entry = await _setup(hass, client)
    data = entry.runtime_data
    assert data.health["1"].update_interval == timedelta(minutes=15)
    assert data.backups["1"].update_interval == timedelta(minutes=10)
    assert data.maintenance.update_interval == timedelta(seconds=60)

    # Polling runs while something listens: state every 60 s, windows only every 15 min.
    data.maintenance.async_add_listener(lambda: None)
    client.get_maintenance.reset_mock()
    client.get_maintenance_windows.reset_mock()
    for _ in range(3):
        await _tick(hass, freezer, 61)
    assert client.get_maintenance.await_count == 3
    assert client.get_maintenance_windows.await_count == 0
    for _ in range(15):
        await _tick(hass, freezer, 61)
    assert client.get_maintenance_windows.await_count == 1


async def test_polling_follows_listeners(hass, freezer):
    client = _client()
    entry = await _setup(hass, client)
    data = entry.runtime_data
    # The failed-backups sensor listens, so the coordinator polls (spec 4.5).
    client.get_backup_runs.reset_mock()
    await _tick(hass, freezer, 601)
    assert client.get_backup_runs.await_count == 1
    # With every listener gone (the entry unloaded) it stops polling.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not data.backups["1"]._listeners
    client.get_backup_runs.reset_mock()
    await _tick(hass, freezer, 601)
    client.get_backup_runs.assert_not_called()


@pytest.mark.parametrize("feature", ["health", "backups", "maintenance"])
@pytest.mark.parametrize(
    "error", [McHarborPermissionError(), McHarborApiError("HTTP 404", 404)], ids=["403", "404"]
)
async def test_feature_403_stops_polling(hass, freezer, feature, error):
    client = _client()
    methods = {
        "health": client.get_health_summary,
        "backups": client.get_backup_runs,
        "maintenance": client.get_maintenance,
    }
    methods[feature].side_effect = error
    entry = await _setup(hass, client)
    data = entry.runtime_data
    coordinator = (
        data.maintenance if feature == "maintenance" else getattr(data, feature)["1"]
    )
    coordinator.async_add_listener(lambda: None)
    assert methods[feature].await_count == 1
    assert entry.state is ConfigEntryState.LOADED

    for _ in range(3):
        await _tick(hass, freezer, 3600)
    await coordinator.async_refresh()
    await coordinator.async_request_refresh()
    await hass.async_block_till_done()
    assert methods[feature].await_count == 1
    assert entry.state is ConfigEntryState.LOADED


async def test_other_errors_keep_polling(hass, freezer):
    client = _client()
    client.get_backup_runs.side_effect = McHarborConnectionError()
    entry = await _setup(hass, client)
    coordinator = entry.runtime_data.backups["1"]
    coordinator.async_add_listener(lambda: None)
    assert client.get_backup_runs.await_count == 1
    assert not coordinator.last_update_success
    await _tick(hass, freezer, 601)
    assert client.get_backup_runs.await_count == 2
    assert entry.state is ConfigEntryState.LOADED


async def test_coordinators_shut_down_on_unload(hass):
    client = _client()
    entry = await _setup(hass, client)
    data = entry.runtime_data
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert data.health["1"]._shutdown_requested
    assert data.backups["1"]._shutdown_requested
    assert data.maintenance._shutdown_requested


def _two_env_maintenance(hass, denied: str):
    client = _client()
    first, other = (MaintenanceState.from_api(d) for d in _rows("maintenance.json"))
    client.get_maintenance.return_value = [
        replace(first, environment_id="1"),
        replace(other, environment_id="2"),
    ]
    windows = [MaintenanceWindow.from_api(d) for d in _rows("maintenance_windows.json")]

    async def get_windows(env_id):
        if env_id == denied:
            raise McHarborPermissionError()
        return windows

    client.get_maintenance_windows.side_effect = get_windows
    return client, MaintenanceCoordinator(hass, client, ["1", "2"])


async def test_maintenance_403_for_one_environment_stops_only_that_one(hass, freezer):
    client, coordinator = _two_env_maintenance(hass, denied="1")
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert not coordinator.stopped
    assert coordinator.stopped_for("1")
    assert not coordinator.stopped_for("2")
    assert set(coordinator.data.states) == {"2"}
    assert set(coordinator.data.windows) == {"2"}

    client.get_maintenance_windows.reset_mock()
    freezer.tick(timedelta(hours=1))
    await coordinator.async_refresh()
    assert [c.args[0] for c in client.get_maintenance_windows.await_args_list] == ["2"]
    assert set(coordinator.data.states) == {"2"}


async def test_maintenance_stops_when_every_environment_is_refused(hass, freezer):
    client = _client()
    client.get_maintenance_windows.side_effect = McHarborPermissionError()
    coordinator = MaintenanceCoordinator(hass, client, ["1", "2"])
    await coordinator.async_refresh()
    assert coordinator.stopped
    client.get_maintenance.reset_mock()
    await coordinator.async_refresh()
    client.get_maintenance.assert_not_called()
