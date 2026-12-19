"""Automatic removal of devices whose container or stack is gone from McHarbor."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.mcharbor.api.errors import McHarborConnectionError
from custom_components.mcharbor.cleanup import remove_disabled_feature_entities
from custom_components.mcharbor.const import (
    CONF_CONTAINERS,
    CONF_FEATURES,
    CONF_REMOVE_GONE_HOURS,
    CONF_STACKS,
    DOMAIN,
)
from tests._setup import (
    IID,
    NARROW,
    container,
    env,
    make_client,
    make_entry,
    patched,
    result,
    setup,
    stack,
)

GONE_STACK = f"{IID}_stack_gone"
GONE_CONTAINER = f"{IID}_1_container_gone"


def _device(hass, entry, ident):
    return dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ident), entry.entry_id)


def _register(hass, entry, *idents):
    registry = dr.async_get(hass)
    for ident in idents:
        registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, ident)})


async def _update(hass, entry):
    """Let the environment report an update, as after a refresh."""
    coordinator = entry.runtime_data.environments["1"]
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()


def _store_key(entry):
    return f"{DOMAIN}_gone_{entry.entry_id}"


async def test_off_by_default(hass, freezer):
    entry = make_entry()
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK)
    await setup(hass, entry, make_client())
    freezer.tick(timedelta(days=400))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is not None


async def test_gone_devices_are_removed_after_the_set_days(hass, freezer, hass_storage):
    entry = make_entry(**{CONF_REMOVE_GONE_HOURS: 7 * 24})
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK, GONE_CONTAINER)
    await setup(hass, entry, make_client())
    assert set(hass_storage[_store_key(entry)]["data"]["since"]) == {GONE_STACK, GONE_CONTAINER}

    freezer.tick(timedelta(days=6))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is not None
    assert _device(hass, entry, GONE_CONTAINER) is not None

    freezer.tick(timedelta(days=1))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is None
    assert _device(hass, entry, GONE_CONTAINER) is None
    # What McHarbor still has stays, and so do the instance and environment.
    for ident in (f"{IID}_stack_media", f"{IID}_1_container_plex", f"{IID}_1", IID):
        assert _device(hass, entry, ident) is not None
    assert hass_storage[_store_key(entry)]["data"]["since"] == {}


async def test_coming_back_restarts_the_wait(hass, freezer):
    entry = make_entry(**{CONF_REMOVE_GONE_HOURS: 7 * 24})
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK)
    await setup(hass, entry, make_client())
    stacks = entry.runtime_data.environments["1"].data.stacks

    freezer.tick(timedelta(days=5))
    stacks["gone"] = stacks["media"]  # back in McHarbor
    await _update(hass, entry)
    del stacks["gone"]  # and gone again
    await _update(hass, entry)

    freezer.tick(timedelta(days=5))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is not None


async def test_unreadable_environment_neither_removes_nor_restarts(hass, freezer):
    entry = make_entry(**{CONF_REMOVE_GONE_HOURS: 7 * 24})
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK)
    await setup(hass, entry, make_client())
    coordinator = entry.runtime_data.environments["1"]

    freezer.tick(timedelta(days=8))
    coordinator.last_update_success = False
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert _device(hass, entry, GONE_STACK) is not None

    coordinator.last_update_success = True
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is None


async def test_wait_survives_a_restart(hass, hass_storage):
    entry = make_entry(**{CONF_REMOVE_GONE_HOURS: 7 * 24})
    since = (dt_util.utcnow() - timedelta(days=8)).isoformat()
    hass_storage[_store_key(entry)] = {
        "version": 1,
        "key": _store_key(entry),
        "data": {"since": {GONE_STACK: since}},
    }
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK)
    await setup(hass, entry, make_client())
    assert _device(hass, entry, GONE_STACK) is None


async def test_turning_it_off_forgets_the_times(hass, hass_storage):
    entry = make_entry()
    hass_storage[_store_key(entry)] = {
        "version": 1,
        "key": _store_key(entry),
        "data": {"since": {GONE_STACK: dt_util.utcnow().isoformat()}},
    }
    await setup(hass, entry, make_client())
    assert _store_key(entry) not in hass_storage


# ---- devices no longer followed ---------------------------------------------------------


def _two_stacks():
    return make_client(
        stacks=[replace(stack(n), type="managed") for n in ("media", "other")],
        containers=[container("plex", stack="media"), container("redis", stack="other")],
    )


async def _reload_with(hass, entry, client, **options):
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    with patched(client):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


async def test_cleanup_removes_devices_no_longer_followed(hass):
    entry = make_entry()
    client = _two_stacks()
    await setup(hass, entry, client)
    for ident in (f"{IID}_stack_other", f"{IID}_1_container_redis"):
        assert _device(hass, entry, ident) is not None

    await _reload_with(hass, entry, client, **{CONF_STACKS: ["media"]})

    for ident in (f"{IID}_stack_other", f"{IID}_1_container_redis"):
        assert _device(hass, entry, ident) is None
    for ident in (f"{IID}_stack_media", f"{IID}_1_container_plex", f"{IID}_1", IID):
        assert _device(hass, entry, ident) is not None
    registry = er.async_get(hass)
    assert not [
        e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if "other" in e.unique_id or "redis" in e.unique_id
    ]


async def test_cleanup_keeps_a_stack_followed_through_a_container(hass):
    entry = make_entry()
    client = _two_stacks()
    await setup(hass, entry, client)
    await _reload_with(hass, entry, client, **{CONF_CONTAINERS: ["redis"]})
    assert _device(hass, entry, f"{IID}_stack_other") is not None
    assert _device(hass, entry, f"{IID}_1_container_redis") is not None
    assert _device(hass, entry, f"{IID}_stack_media") is None
    assert _device(hass, entry, f"{IID}_1_container_plex") is None


async def test_cleanup_leaves_devices_of_unread_environments(hass):
    entry = make_entry()
    client = _two_stacks()
    await setup(hass, entry, client)
    client.get_containers.side_effect = McHarborConnectionError("down")
    client.get_stacks.side_effect = McHarborConnectionError("down")
    await _reload_with(hass, entry, client, **{CONF_STACKS: ["media"]})
    # Nothing could be read, so nothing is judged (and setup got as far as cleanup).
    assert entry.state is ConfigEntryState.LOADED
    assert _device(hass, entry, f"{IID}_stack_other") is not None
    assert _device(hass, entry, f"{IID}_1_container_redis") is not None


async def test_cleanup_judges_the_read_environment_and_spares_the_unread_one(hass):
    envs = [env("1"), env("2", name="Remote")]
    down: set[str] = set()
    client = make_client(envs=envs)

    async def stacks(env_id):
        if env_id in down:
            raise McHarborConnectionError("down")
        if env_id == "1":
            return [replace(stack(n), type="managed") for n in ("media", "dropme")]
        return [replace(stack("other"), environment_id="2", type="managed")]

    async def containers(env_id):
        if env_id in down:
            raise McHarborConnectionError("down")
        if env_id == "1":
            return [container("plex", stack="media"), container("gone-soon", stack="dropme")]
        return [container("redis", stack="other")]

    client.get_stacks.side_effect = stacks
    client.get_containers.side_effect = containers
    validation = result(envs=envs)
    entry = make_entry(selected=("1", "2"))
    await setup(hass, entry, client, validation=validation)
    # A stack name is unique per instance, so a stack of the read environment is dropped only
    # when every environment was read: "dropme" stays while environment 2 is unread.
    kept = (f"{IID}_stack_other", f"{IID}_2_container_redis", f"{IID}_stack_dropme")
    judged = (f"{IID}_1_container_gone-soon",)
    for ident in (*kept, *judged):
        assert _device(hass, entry, ident) is not None

    # Environment 2 cannot be read at the reload; environment 1 can.
    down.add("2")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_STACKS: ["media"]}
    )
    with patched(client, validation=validation):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.environments["2"].data is None
    # Cleanup ran: a container of the read environment that nobody follows is gone ...
    for ident in judged:
        assert _device(hass, entry, ident) is None
    # ... and nothing is judged that an unread environment may hold.
    for ident in kept:
        assert _device(hass, entry, ident) is not None
    assert _device(hass, entry, f"{IID}_stack_media") is not None

    # Once environment 2 is read again, the stack nobody follows goes too.
    down.clear()
    with patched(client, validation=validation):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert _device(hass, entry, f"{IID}_stack_dropme") is None
    assert _device(hass, entry, f"{IID}_stack_other") is None


async def test_instance_entities_are_judged_by_the_whole_key(hass):
    # approvals.view is held only in environment "2", which this entry does not follow. The
    # instance device is judged by the key as a whole, so its approvals entity stays; the
    # union over the followed environments alone would not hold the feature and drop it.
    perms = replace(NARROW, environments={"2": frozenset({"approvals.view"})})
    entry = make_entry()
    client = _two_stacks()
    await setup(hass, entry, client, validation=result(perms=perms))
    registry = er.async_get(hass)
    assert registry.async_get("event.mcharbor_approvals") is not None
    # The platform adds a removed entity again, so watch the registry for the removal itself.
    changes = async_capture_events(hass, er.EVENT_ENTITY_REGISTRY_UPDATED)
    with patched(client, validation=result(perms=perms)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    removed = [e for e in changes if e.data["action"] == "remove"]
    assert not [e for e in removed if e.data["entity_id"] == "event.mcharbor_approvals"]
    assert registry.async_get("event.mcharbor_approvals") is not None


async def test_instance_entities_are_judged_without_environments(hass):
    entry = make_entry(**{CONF_FEATURES: {"approvals": False}})
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, IID)}
    )
    kept = entities.async_get_or_create(
        "event", DOMAIN, f"{IID}_approvals", config_entry=entry, device_id=device.id
    )
    data = SimpleNamespace(
        instance_id=IID, permissions=NARROW, environments={}, environment_info={}, alerts=None
    )
    remove_disabled_feature_entities(entities, devices, entry, data)
    assert entities.async_get(kept.entity_id) is None


async def test_cleanup_leaves_gone_devices_to_the_gone_remover(hass):
    entry = make_entry(**{CONF_STACKS: ["media"]})
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK, GONE_CONTAINER)
    await setup(hass, entry, _two_stacks())
    assert _device(hass, entry, GONE_STACK) is not None
    assert _device(hass, entry, GONE_CONTAINER) is not None


def _alert_entities(hass, entry):
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{IID}_1")}
    )
    sensor = entities.async_get_or_create(
        "sensor", DOMAIN, f"{IID}_1_firing_alerts", config_entry=entry, device_id=device.id
    )
    event = entities.async_get_or_create(
        "event", DOMAIN, f"{IID}_1_alerts", config_entry=entry, device_id=device.id
    )
    return entities, devices, sensor, event


async def test_alert_entities_go_when_alerts_are_only_scoped(hass):
    # alerts.view held only in environment 1 means no alerts coordinator (data.alerts is
    # None); entities left from when the key held it globally must not linger.
    entry = make_entry()
    entry.add_to_hass(hass)
    entities, devices, sensor, event = _alert_entities(hass, entry)
    perms = replace(NARROW, environments={"1": frozenset({"alerts.view"})})
    data = SimpleNamespace(
        instance_id=IID, permissions=perms, environments={"1": object()}, alerts=None
    )
    remove_disabled_feature_entities(entities, devices, entry, data)
    assert entities.async_get(sensor.entity_id) is None
    assert entities.async_get(event.entity_id) is None


async def test_alert_entities_stay_while_the_alerts_coordinator_exists(hass):
    entry = make_entry()
    entry.add_to_hass(hass)
    entities, devices, sensor, event = _alert_entities(hass, entry)
    perms = replace(NARROW, environments={"1": frozenset({"alerts.view"})})
    data = SimpleNamespace(
        instance_id=IID, permissions=perms, environments={"1": object()}, alerts=object()
    )
    remove_disabled_feature_entities(entities, devices, entry, data)
    assert entities.async_get(sensor.entity_id) is not None
    assert entities.async_get(event.entity_id) is not None
