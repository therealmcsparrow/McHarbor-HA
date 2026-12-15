"""Automatic removal of devices whose container or stack is gone from McHarbor."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from custom_components.mcharbor.const import CONF_REMOVE_GONE_HOURS, DOMAIN
from tests._setup import IID, make_client, make_entry, setup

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
