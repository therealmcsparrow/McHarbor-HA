"""Tests for the binary sensors."""

from __future__ import annotations

from homeassistant.const import STATE_OFF, STATE_ON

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
