"""The device-removal delay is set in hours (option `remove_gone_hours`), not days."""

from __future__ import annotations

from datetime import timedelta

import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from custom_components.mcharbor.const import CONF_ENVIRONMENTS, DOMAIN
from tests._setup import IID, make_client, make_entry, setup

HOURS = "remove_gone_hours"
DAYS = "remove_gone_days"
GONE_STACK = f"{IID}_stack_gone"
GONE_CONTAINER = f"{IID}_1_container_gone"


def _device(hass, entry, ident):
    return dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ident), entry.entry_id)


def _register(hass, entry, *idents):
    registry = dr.async_get(hass)
    for ident in idents:
        registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, ident)})


async def _update(hass, entry):
    coordinator = entry.runtime_data.environments["1"]
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()


@pytest.mark.parametrize("hours", [1, 5, 48])
async def test_removed_after_n_hours_not_before(hass, freezer, hours):
    entry = make_entry(**{HOURS: hours})
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK, GONE_CONTAINER)
    await setup(hass, entry, make_client())

    freezer.tick(timedelta(hours=hours) - timedelta(minutes=1))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is not None
    assert _device(hass, entry, GONE_CONTAINER) is not None

    freezer.tick(timedelta(minutes=1))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is None
    assert _device(hass, entry, GONE_CONTAINER) is None
    assert _device(hass, entry, f"{IID}_1_container_plex") is not None


async def test_zero_hours_never_removes(hass, freezer):
    entry = make_entry(**{HOURS: 0})
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK)
    await setup(hass, entry, make_client())
    freezer.tick(timedelta(days=400))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is not None


async def test_stored_days_are_converted_to_hours_once(hass):
    entry = make_entry(**{DAYS: 2})
    await setup(hass, entry, make_client())
    assert entry.options[HOURS] == 48
    assert DAYS not in entry.options
    assert entry.options[CONF_ENVIRONMENTS] == ["1"]  # other options are untouched


async def test_stored_days_zero_stays_never(hass):
    entry = make_entry(**{DAYS: 0})
    await setup(hass, entry, make_client())
    assert entry.options[HOURS] == 0
    assert DAYS not in entry.options


async def test_migrated_days_drive_the_removal(hass, freezer):
    entry = make_entry(**{DAYS: 2})
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK)
    await setup(hass, entry, make_client())

    freezer.tick(timedelta(hours=47, minutes=59))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is not None
    freezer.tick(timedelta(minutes=1))
    await _update(hass, entry)
    assert _device(hass, entry, GONE_STACK) is None


async def test_hours_already_set_are_not_overwritten_by_a_stale_days_key(hass):
    entry = make_entry(**{HOURS: 5, DAYS: 2})
    await setup(hass, entry, make_client())
    assert entry.options[HOURS] == 5
    assert DAYS not in entry.options


async def test_wait_survives_a_restart_in_hours(hass, hass_storage):
    entry = make_entry(**{HOURS: 6})
    key = f"{DOMAIN}_gone_{entry.entry_id}"
    since = (dt_util.utcnow() - timedelta(hours=7)).isoformat()
    hass_storage[key] = {"version": 1, "key": key, "data": {"since": {GONE_STACK: since}}}
    entry.add_to_hass(hass)
    _register(hass, entry, GONE_STACK)
    await setup(hass, entry, make_client())
    assert _device(hass, entry, GONE_STACK) is None


async def test_options_form_offers_hours_with_max_8760(hass, mock_client):
    from tests.test_config_flow import _entry

    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "follow"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_ENVIRONMENTS: ["1"]}
    )
    assert result["step_id"] == "features"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "behaviour"
    keys = {str(k): k for k in result["data_schema"].schema}
    assert HOURS in keys
    assert DAYS not in keys
    selector = result["data_schema"].schema[keys[HOURS]].validators[0]
    assert selector.config["max"] == 8760
    assert selector.config["min"] == 0
    assert selector.config["unit_of_measurement"] == "h"
    assert keys[HOURS].default() == 0

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"update_interval_hours": 6, "alert_notifications": True, HOURS: 8760},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[HOURS] == 8760

    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(vol.Invalid):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_ENVIRONMENTS: ["1"], "update_interval_hours": 6, "alert_notifications": True,
             HOURS: 8761},
        )
