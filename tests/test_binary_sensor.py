"""Tests for the binary sensors."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mcharbor.api.errors import McHarborPermissionError
from custom_components.mcharbor.api.models import MaintenanceState, Permissions
from custom_components.mcharbor.const import CONF_FEATURES
from tests._setup import env, make_client, make_entry, result, setup


async def test_connected_on(hass):
    await setup(hass, make_entry(), make_client())
    assert hass.states.get("binary_sensor.local_connected").state == STATE_ON


async def test_offline_environment_only_its_entities_unavailable(hass):
    client = make_client(envs=[env("1"), env("2", "Edge", agent_status="disconnected")])
    entry = make_entry(selected=("1", "2"))
    await setup(hass, entry, client, validation=result(envs=[env("1"), env("2", "Edge")]))

    # Connected stays available and shows off.
    assert hass.states.get("binary_sensor.edge_connected").state == STATE_OFF
    assert hass.states.get("sensor.edge_containers_running").state == "unavailable"
    # The healthy environment is untouched.
    assert hass.states.get("binary_sensor.local_connected").state == STATE_ON
    assert hass.states.get("sensor.local_containers_running").state == "2"


async def test_connected_turns_off_when_environment_drops(hass):
    client = make_client()
    entry = make_entry()
    await setup(hass, entry, client)
    client.get_environments.return_value = [env("1", agent_status="disconnected")]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.local_connected").state == STATE_OFF


# ---- maintenance ----------------------------------------------------------------------


async def test_maintenance_binary_on_within_one_poll(hass, freezer):
    client = make_client()
    await setup(hass, make_entry(), client)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("binary_sensor.local_maintenance").state == STATE_OFF

    client.get_maintenance.return_value = [
        MaintenanceState.from_api(
            {
                "environmentId": "1",
                "reason": "Disk swap",
                "until": "2026-12-18T14:00:00Z",
                "source": "window",
                "startedAt": "2026-12-18T12:00:00Z",
            }
        ),
        # An environment that is not followed never shows.
        MaintenanceState.from_api({"environmentId": "9", "source": "manual"}),
    ]
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.local_maintenance")
    assert state.state == STATE_ON
    assert state.attributes["reason"] == "Disk swap"
    assert state.attributes["source"] == "window"
    assert dt_util.parse_datetime(state.attributes["until"]) == dt_util.parse_datetime(
        "2026-12-18T14:00:00Z"
    )

    client.get_maintenance.return_value = []
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.local_maintenance").state == STATE_OFF


async def test_maintenance_only_in_environments_where_the_feature_is_on(hass):
    client = make_client(envs=[env("1"), env("2", "Edge")])
    # Maintenance is read per environment: environments.view held in environment 1 only.
    perms = Permissions(
        permissions=frozenset({"containers.view", "stacks.view", "events.view"}),
        wildcard=False,
        environments={"1": frozenset({"environments.view"})},
    )
    entry = make_entry(selected=("1", "2"))
    envs = [env("1"), env("2", "Edge")]
    await setup(hass, entry, client, validation=result(envs=envs, perms=perms))
    assert hass.states.get("binary_sensor.local_maintenance") is not None
    assert hass.states.get("binary_sensor.edge_maintenance") is None


async def test_maintenance_feature_off_creates_nothing(hass):
    entry = make_entry(**{CONF_FEATURES: {"maintenance": False}})
    client = make_client()
    await setup(hass, entry, client)
    assert hass.states.get("binary_sensor.local_maintenance") is None
    assert entry.runtime_data.maintenance is None
    client.get_maintenance.assert_not_called()


async def test_maintenance_unavailable_after_the_endpoint_refuses(hass):
    entry = make_entry()
    await setup(hass, entry, make_client())
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = entry.runtime_data.maintenance
    coordinator._stop(McHarborPermissionError())
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.local_maintenance").state == "unavailable"
