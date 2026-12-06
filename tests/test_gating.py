"""Offline isolation and per-environment permission gating of controls and updates."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from homeassistant.components.update import UpdateEntityFeature
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er

from custom_components.mcharbor.api.errors import McHarborConnectionError
from custom_components.mcharbor.api.models import Permissions
from custom_components.mcharbor.const import DOMAIN
from tests._setup import IID, container, env, make_client, make_entry, result, setup, stack

MANAGE_ALL = Permissions(
    permissions=frozenset(
        {"environments.view", "containers.view", "stacks.view", "stacks.manage",
         "containers.manage", "events.view"}
    ),
    wildcard=False,
)
ENV_SCOPED = Permissions(
    permissions=frozenset({"environments.view", "containers.view", "stacks.view"}),
    wildcard=False,
    environments={"1": frozenset({"stacks.manage", "containers.manage"})},
)
ENVS = [env("1"), env("2", name="Remote")]


def _two_env_client():
    client = make_client(envs=ENVS)

    async def stacks(env_id):
        if env_id == "1":
            return [replace(stack(), type="managed")]
        return [replace(stack("other"), environment_id="2", type="managed")]

    async def containers(env_id):
        return [container("plex")] if env_id == "1" else [container("redis", stack="other")]

    client.get_stacks.side_effect = stacks
    client.get_containers.side_effect = containers
    return client


async def _setup(hass, perms):
    client = _two_env_client()
    entry = make_entry(selected=("1", "2"))
    await setup(hass, entry, client, validation=result(envs=ENVS, perms=perms))
    return entry, client


def _entity_id(hass, platform, unique_suffix):
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{IID}_{unique_suffix}")
    return entity_id


async def test_offline_env_makes_its_controls_and_updates_unavailable(hass):
    entry, client = await _setup(hass, MANAGE_ALL)
    mine = {
        "sensor": "stack_media_status",
        "switch": "stack_media_running",
        "button": "stack_media_restart",
        "update": "stack_media_update",
    }
    other = {k: v.replace("media", "other") for k, v in mine.items()}
    for platform, suffix in {**mine}.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state != STATE_UNAVAILABLE
    for platform, suffix in other.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state != STATE_UNAVAILABLE

    # Environment 2 has data; now its refresh fails.
    original = client.get_containers.side_effect

    async def failing(env_id):
        if env_id == "2":
            raise McHarborConnectionError("down")
        return await original(env_id)

    client.get_containers.side_effect = failing
    await entry.runtime_data.environments["2"].async_refresh()
    await hass.async_block_till_done()

    for platform, suffix in other.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state == STATE_UNAVAILABLE, (
            platform
        )
    for platform, suffix in mine.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state != STATE_UNAVAILABLE, (
            platform
        )


async def test_env_scoped_manage_gates_buttons_and_install(hass):
    await _setup(hass, ENV_SCOPED)
    registry = er.async_get(hass)
    # Controls only in environment 1.
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_stack_media_restart")
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_stack_other_restart") is None
    # Update entities exist in both, but INSTALL is offered only where manage is held.
    mine = hass.states.get(_entity_id(hass, "update", "stack_media_update"))
    other = hass.states.get(_entity_id(hass, "update", "stack_other_update"))
    assert mine.attributes["supported_features"] & UpdateEntityFeature.INSTALL
    assert not other.attributes["supported_features"] & UpdateEntityFeature.INSTALL


async def test_runtime_client_sends_versioned_user_agent(hass):
    manifest = json.loads(
        (Path(__file__).parents[1] / "custom_components" / "mcharbor" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    entry = make_entry()
    handles = await setup(hass, entry, make_client())
    kwargs = handles.client_cls.call_args.kwargs
    assert kwargs["user_agent"] == f"HomeAssistant-McHarbor/{manifest['version']}"
