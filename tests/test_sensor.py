"""Tests for the sensors."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.mcharbor.const import DOMAIN
from tests._setup import (
    IID,
    container,
    make_client,
    make_entry,
    pre_enable,
    setup,
    stack,
)


async def test_containers_running_count(hass):
    client = make_client(
        containers=[container("a"), container("b", state="exited"), container("c")]
    )
    await setup(hass, make_entry(), client)
    assert hass.states.get("sensor.local_containers_running").state == "2"


async def test_stack_status(hass):
    await setup(hass, make_entry(), make_client())
    state = hass.states.get("sensor.media_status")
    assert state.state == "running"
    assert state.attributes["options"] == ["running", "partial", "stopped", "unknown"]


async def test_stack_status_unknown_value_maps_to_unknown(hass):
    client = make_client(stacks=[stack(status="weird")])
    await setup(hass, make_entry(), client)
    assert hass.states.get("sensor.media_status").state == "unknown"


async def test_container_entities_disabled_by_default(hass):
    await setup(hass, make_entry(), make_client())
    registry = er.async_get(hass)
    for key in ("state", "cpu", "memory"):
        uid = f"{IID}_1_container_plex_{key}"
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, uid)
        assert entity_id is not None
        entry = registry.async_get(entity_id)
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


async def test_container_state_and_health_attribute(hass):
    client = make_client(containers=[container("plex", status="Up 2 hours (healthy)")])
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client)
    state = hass.states.get("sensor.plex_state")
    assert state.state == "running"
    assert state.attributes["health"] == "healthy"
    assert "unknown" in state.attributes["options"]


async def test_container_unknown_state_maps_to_unknown(hass):
    client = make_client(containers=[container("plex", state="weird")])
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client)
    assert hass.states.get("sensor.plex_state").state == "unknown"


async def test_enabling_cpu_sensor_turns_on_stats(hass):
    client = make_client()
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_cpu", "plex_cpu")
    pre_enable(hass, entry, "sensor", "1_container_plex_memory", "plex_memory")
    await setup(hass, entry, client)
    coordinator = entry.runtime_data.environments["1"]
    assert coordinator.stats_wanted
    await coordinator.async_refresh()
    assert hass.states.get("sensor.plex_cpu").state == "12.5"
    assert hass.states.get("sensor.plex_memory").state == "33.0"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not coordinator.stats_wanted


async def test_no_stats_requested_when_sensors_disabled(hass):
    entry = make_entry()
    await setup(hass, entry, make_client())
    assert not entry.runtime_data.environments["1"].stats_wanted


async def test_new_container_after_setup_adds_entities(hass):
    client = make_client()
    entry = make_entry()
    await setup(hass, entry, client)
    client.get_containers.return_value = [
        *client.get_containers.return_value,
        container("sonarr", stack="arr"),
    ]
    client.get_stacks.return_value = [stack(), stack("arr")]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("sensor.arr_status").state == "running"
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{IID}_1_container_sonarr_state")
    devices = dr.async_get(hass)
    sonarr = devices.async_get_device_by_identifier(
        (DOMAIN, f"{IID}_1_container_sonarr"), entry.entry_id
    )
    arr = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_stack_arr"), entry.entry_id)
    assert sonarr is not None
    assert sonarr.via_device_id == arr.id


async def test_vanished_stack_unavailable(hass):
    client = make_client()
    entry = make_entry()
    await setup(hass, entry, client)
    assert hass.states.get("sensor.media_status").state == "running"
    client.get_stacks.return_value = []
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.media_status").state == "unavailable"


async def test_vanished_container_unavailable(hass):
    client = make_client()
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client)
    client.get_containers.return_value = []
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.plex_state").state == "unavailable"


async def test_container_seen_before_its_stack_is_reparented_to_it(hass):
    client = make_client(containers=[container("plex")], stacks=[])
    entry = make_entry()
    await setup(hass, entry, client)
    devices = dr.async_get(hass)
    ident = (DOMAIN, f"{IID}_1_container_plex")
    env_dev = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_1"), entry.entry_id)
    first = devices.async_get_device_by_identifier(ident, entry.entry_id)
    assert first is not None
    assert first.via_device_id == env_dev.id

    client.get_stacks.return_value = [stack()]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    plex = devices.async_get_device_by_identifier(ident, entry.entry_id)
    media = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_stack_media"), entry.entry_id)
    assert plex is not None
    assert plex.via_device_id == media.id


async def test_container_whose_stack_is_never_listed_stays_under_environment(hass):
    client = make_client(containers=[container("plex")], stacks=[])
    entry = make_entry()
    await setup(hass, entry, client)
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    devices = dr.async_get(hass)
    env_dev = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_1"), entry.entry_id)
    plex = devices.async_get_device_by_identifier(
        (DOMAIN, f"{IID}_1_container_plex"), entry.entry_id
    )
    assert plex.via_device_id == env_dev.id
    assert er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{IID}_1_container_plex_state"
    )
