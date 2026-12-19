"""The Assist option: hidden-by-integration default at entity creation (spec 4.8)."""

from __future__ import annotations

from homeassistant.helpers import entity_registry as er

from custom_components.mcharbor.api.models import Permissions
from custom_components.mcharbor.const import (
    ASSIST_FOLLOW,
    ASSIST_HIDE_ALL,
    ASSIST_HIDE_CONTROLS,
    CONF_ASSIST,
    CONF_FEATURES,
)
from tests._setup import container, make_client, make_entry, patched, result, setup

EVERYTHING = Permissions(permissions=frozenset(), wildcard=True)
CONTROLS = {"switch", "button", "update"}
FEATURES_ON = {CONF_FEATURES: {"alert_ack": True, "approvals": True}}


def _entries(hass, entry) -> list[er.RegistryEntry]:
    return er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)


async def _setup(hass, **options):
    entry = make_entry(**FEATURES_ON, **options)
    await setup(hass, entry, make_client(), validation=result(perms=EVERYTHING))
    return entry


def _hidden(entries) -> set[str]:
    return {
        e.entity_id
        for e in entries
        if e.hidden_by is not None
    }


async def test_hide_controls_hides_switch_button_update_only(hass):
    entry = await _setup(hass, **{CONF_ASSIST: ASSIST_HIDE_CONTROLS})
    entries = _entries(hass, entry)
    domains = {e.domain for e in entries}
    # The check below must cover the controls and at least the other platforms in use.
    assert CONTROLS <= domains
    assert {"sensor", "binary_sensor", "event", "calendar"} <= domains
    for e in entries:
        if e.domain in CONTROLS:
            assert e.hidden_by is er.RegistryEntryHider.INTEGRATION, e.entity_id
        else:
            assert e.hidden_by is None, e.entity_id


async def test_hide_all_hides_everything(hass):
    entry = await _setup(hass, **{CONF_ASSIST: ASSIST_HIDE_ALL})
    entries = _entries(hass, entry)
    assert {"sensor", "binary_sensor", "event", "calendar"} | CONTROLS <= {
        e.domain for e in entries
    }
    for e in entries:
        assert e.hidden_by is er.RegistryEntryHider.INTEGRATION, e.entity_id


async def test_follow_hides_nothing(hass):
    for options in ({CONF_ASSIST: ASSIST_FOLLOW}, {}):
        entry = await _setup(hass, **options)
        entries = _entries(hass, entry)
        assert entries
        assert _hidden(entries) == set()
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()


async def test_existing_entities_unchanged_on_option_change(hass):
    client = make_client(containers=[container("plex")])
    entry = make_entry(**FEATURES_ON)
    await setup(hass, entry, client, validation=result(perms=EVERYTHING))
    before = {e.entity_id: e.hidden_by for e in _entries(hass, entry)}
    assert before
    assert _hidden(_entries(hass, entry)) == set()

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ASSIST: ASSIST_HIDE_ALL}
    )
    client.get_containers.return_value = [container("plex"), container("redis")]
    with patched(client, validation=result(perms=EVERYTHING)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    after = {e.entity_id: e.hidden_by for e in _entries(hass, entry)}
    # Entities that existed keep their exposure; only the new ones are hidden.
    assert {k: v for k, v in after.items() if k in before} == before
    new = {k: v for k, v in after.items() if k not in before}
    assert new
    assert all(v is er.RegistryEntryHider.INTEGRATION for v in new.values())
