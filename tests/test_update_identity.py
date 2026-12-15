"""Devices and entities keep their identity through an update, whoever starts it."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.mcharbor.api.models import Container
from custom_components.mcharbor.api.sse import SseEvent
from custom_components.mcharbor.const import DOMAIN
from tests._setup import IID, PROJECT, make_client, make_entry, patched, setup, stack


def _raw(name, cid, state="running", labels=None, **extra):
    return {"Id": cid, "Names": [f"/{name}"], "Image": "img", "State": state,
            "Labels": labels if labels is not None else {PROJECT: "media"}, **extra}


def _list(*raws):
    return [Container.from_api(r) for r in raws]


def _snapshot(hass, entry):
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    return (
        {d.id: (frozenset(d.identifiers), d.via_device_id)
         for d in dr.async_entries_for_config_entry(devices, entry.entry_id)},
        {e.unique_id: e.entity_id
         for e in er.async_entries_for_config_entry(entities, entry.entry_id)},
    )


async def _refresh(hass, entry):
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()


async def test_ha_started_in_the_middle_of_an_update_adds_nothing(hass):
    """Home Assistant restarts while only the renamed old container is listed."""
    plex = _raw("plex", "id-1")
    client = make_client(containers=_list(plex), stacks=[stack()])
    entry = make_entry()
    entry.add_to_hass(hass)
    await setup(hass, entry, client)
    before = _snapshot(hass, entry)

    # Entry reload (as after a restart), with nothing known yet of plex's new id.
    old = _raw("plex-old-1765195200", "id-1", state="exited")
    client.get_containers.return_value = _list(old)
    with patched(client):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        for step in ([old], [old, _raw("mcharbor-recreate-0123456789ab-x", "id-2", "created")],
                     [_raw("plex", "id-2")]):
            client.get_containers.return_value = _list(*step)
            await _refresh(hass, entry)
    assert _snapshot(hass, entry) == before


async def test_compose_update_of_a_stack_keeps_every_device_and_entity(hass):
    """Compose v2 (old renamed to <id>_<name>, new created under the name), two services."""
    web = _raw("media-web-1", "w1", labels={PROJECT: "media"})
    db = _raw("media-db-1", "d1", labels={PROJECT: "media"})
    client = make_client(containers=_list(web, db), stacks=[stack()])
    entry = make_entry()
    entry.add_to_hass(hass)
    await setup(hass, entry, client)
    before = _snapshot(hass, entry)

    web_old = _raw("0123456789ab_media-web-1", "w1", "exited")
    web_new = _raw("media-web-1", "w2", labels={PROJECT: "media"})
    helper = _raw("zealous_tu", "hh", labels={"com.mcharbor.helper": "compose"})
    for step in ([web_old, db, helper], [web_old, web_new, db], [web_new, db]):
        client.get_containers.return_value = _list(*step)
        await _refresh(hass, entry)
        assert _snapshot(hass, entry) == before


async def test_events_of_an_update_do_not_change_devices_or_entities(hass):
    plex = _raw("plex", "id-1")
    client = make_client(containers=_list(plex), stacks=[stack()])
    entry = make_entry()
    entry.add_to_hass(hass)
    await setup(hass, entry, client)
    coordinator = entry.runtime_data.environments["1"]
    before = _snapshot(hass, entry)

    def event(action, name, cid):
        return SseEvent(event="container", data={
            "action": action,
            "actor": {"id": cid, "attributes": {"name": name, PROJECT: "media"}}})

    for action, name, cid in (
        ("rename", "plex-old-1765195200", "id-1"),
        ("die", "plex-old-1765195200", "id-1"),
        ("create", "mcharbor-recreate-0123456789ab-x", "id-2"),
        ("start", "mcharbor-recreate-0123456789ab-x", "id-2"),
        ("rename", "plex", "id-2"),
        ("start", "plex", "id-2"),
    ):
        coordinator.apply_container_event(event(action, name, cid))
        await hass.async_block_till_done()
        assert _snapshot(hass, entry) == before
        assert set(coordinator.data.containers) == {"plex"}


async def test_container_keeps_its_stack_parent_when_the_link_is_lost_by_a_recreate(hass):
    """McHarbor drops a hand-made stack link when it recreates the container."""
    linked = {**_raw("plex", "id-1", labels={}), "StackName": "media"}
    client = make_client(containers=_list(linked), stacks=[stack()])
    entry = make_entry()
    entry.add_to_hass(hass)
    await setup(hass, entry, client)
    registry = dr.async_get(hass)

    def parent():
        dev = registry.async_get_device_by_identifier(
            (DOMAIN, f"{IID}_1_container_plex"), entry.entry_id)
        return dev.via_device_id

    media = registry.async_get_device_by_identifier((DOMAIN, f"{IID}_stack_media"), entry.entry_id)
    assert parent() == media.id

    client.get_containers.return_value = _list(_raw("plex", "id-2", labels={}))  # link gone
    await _refresh(hass, entry)
    with patched(client):
        await hass.config_entries.async_reload(entry.entry_id)  # e.g. a restart
        await hass.async_block_till_done()
    assert parent() == media.id
