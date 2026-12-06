"""Tests for the stack and container switches and the shared action runner."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import ApprovalHold, Permissions
from custom_components.mcharbor.const import DOMAIN
from tests._setup import (
    IID,
    container,
    env,
    make_client,
    make_entry,
    pre_enable,
    result,
    setup,
    stack,
)

MANAGE = Permissions(
    permissions=frozenset(
        {"environments.view", "containers.view", "stacks.view", "stacks.manage",
         "containers.manage", "events.view"}
    ),
    wildcard=False,
)
HOLD = ApprovalHold(
    approval_id="appr-1", category="stack", required_approvers=1,
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
)


async def _setup(hass, client=None, perms=MANAGE, enable_plex=False, envs=None):
    client = client or make_client()
    entry = make_entry()
    entry.add_to_hass(hass)
    if enable_plex:
        pre_enable(hass, entry, "switch", "1_container_plex_running", "plex_running")
        pre_enable(hass, entry, "button", "1_container_plex_restart", "plex_restart")
    await setup(hass, entry, client, validation=result(perms=perms))
    return entry, client


async def _call(hass, domain, service, entity_id):
    await hass.services.async_call(domain, service, {"entity_id": entity_id}, blocking=True)


async def test_stack_switch_on_calls_up(hass):
    _, client = await _setup(hass, make_client(stacks=[stack(status="stopped")]))
    assert hass.states.get("switch.media_running").state == "off"
    await _call(hass, "switch", "turn_on", "switch.media_running")
    client.stack_action.assert_awaited_once_with("1", "media", "up")


async def test_stack_switch_off_calls_stop(hass):
    _, client = await _setup(hass)
    assert hass.states.get("switch.media_running").state == "on"
    await _call(hass, "switch", "turn_off", "switch.media_running")
    client.stack_action.assert_awaited_once_with("1", "media", "stop")


async def test_partial_stack_is_on(hass):
    await _setup(hass, make_client(stacks=[stack(status="partial")]))
    assert hass.states.get("switch.media_running").state == "on"


async def test_no_control_entities_without_manage_permission(hass):
    await _setup(hass, perms=result().permissions)
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("switch", DOMAIN, f"{IID}_stack_media_running") is None
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_stack_media_restart") is None
    assert registry.async_get_entity_id("switch", DOMAIN, f"{IID}_1_container_plex_running") is None
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_1_container_plex_restart") is None


async def test_env_scoped_manage_permission_creates_controls_only_there(hass):
    client = make_client()

    async def stacks(env_id):
        return [stack()] if env_id == "1" else [replace(stack("other"), environment_id="2")]

    async def containers(env_id):
        return [container("plex")] if env_id == "1" else [container("redis", stack="other")]

    client.get_environments.return_value = [env("1"), env("2", name="Remote")]
    client.get_stacks.side_effect = stacks
    client.get_containers.side_effect = containers
    perms = Permissions(
        permissions=frozenset({"environments.view", "containers.view", "stacks.view"}),
        wildcard=False,
        environments={"1": frozenset({"stacks.manage", "containers.manage"})},
    )
    entry = make_entry(selected=("1", "2"))
    await setup(
        hass,
        entry,
        client,
        validation=result(envs=[env("1"), env("2", name="Remote")], perms=perms),
    )
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("switch", DOMAIN, f"{IID}_stack_media_running")
    assert registry.async_get_entity_id("switch", DOMAIN, f"{IID}_stack_other_running") is None
    assert (
        registry.async_get_entity_id("switch", DOMAIN, f"{IID}_2_container_redis_running") is None
    )


async def test_protected_stack_and_container_have_no_controls(hass):
    protected_container = replace(container("plex"), protected=True)
    client = make_client(
        containers=[protected_container], stacks=[replace(stack(), protected=True)]
    )
    await _setup(hass, client)
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("switch", DOMAIN, f"{IID}_stack_media_running") is None
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_stack_media_restart") is None
    assert registry.async_get_entity_id("switch", DOMAIN, f"{IID}_1_container_plex_running") is None
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_1_container_plex_restart") is None


async def test_container_controls_disabled_by_default(hass):
    await _setup(hass)
    registry = er.async_get(hass)
    for platform, key in (("switch", "running"), ("button", "restart")):
        entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{IID}_1_container_plex_{key}")
        assert entity_id is not None
        assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_container_switch_start_stop(hass):
    _, client = await _setup(
        hass, make_client(containers=[container("plex", state="exited")]), enable_plex=True
    )
    assert hass.states.get("switch.plex_running").state == "off"
    await _call(hass, "switch", "turn_on", "switch.plex_running")
    client.container_action.assert_awaited_once_with("1", "id-plex", "start")
    client.container_action.reset_mock()
    await _call(hass, "switch", "turn_off", "switch.plex_running")
    client.container_action.assert_awaited_once_with("1", "id-plex", "stop")


async def test_action_permission_error_raises_translated(hass):
    _, client = await _setup(hass)
    client.stack_action.side_effect = McHarborPermissionError(
        "secret-key-123 raw message", permission="stacks.manage"
    )
    with pytest.raises(HomeAssistantError) as exc:
        await _call(hass, "switch", "turn_off", "switch.media_running")
    assert exc.value.translation_key == "permission_denied"
    assert exc.value.translation_placeholders == {"permission": "stacks.manage"}
    assert "secret-key-123" not in str(exc.value)
    assert "stacks.manage" in str(exc.value)


async def test_action_permission_error_without_permission_uses_required_name(hass):
    _, client = await _setup(hass)
    client.stack_action.side_effect = McHarborPermissionError("nope")
    with pytest.raises(HomeAssistantError) as exc:
        await _call(hass, "switch", "turn_off", "switch.media_running")
    assert exc.value.translation_placeholders == {"permission": "stacks.manage"}


async def test_action_failure_not_retried(hass):
    _, client = await _setup(hass)
    client.stack_action.side_effect = McHarborApiError("boom secret", 500)
    with pytest.raises(HomeAssistantError) as exc:
        await _call(hass, "switch", "turn_off", "switch.media_running")
    assert exc.value.translation_key == "action_failed"
    assert not exc.value.translation_placeholders
    assert "boom" not in str(exc.value)
    assert client.stack_action.await_count == 1


async def test_approval_required_does_not_raise_and_tracks(hass):
    entry, client = await _setup(hass)
    client.stack_action.side_effect = McHarborApprovalRequired(HOLD)
    with patch.object(entry.runtime_data.approvals, "track") as track:
        await _call(hass, "switch", "turn_off", "switch.media_running")
    assert client.stack_action.await_count == 1
    track.assert_called_once()
    args, kwargs = track.call_args
    assert args == (HOLD,)
    assert kwargs["label"] == "Stop stack media"
    assert kwargs["entity_id"] == "switch.media_running"
    assert kwargs["coordinator"] is entry.runtime_data.environments["1"]


async def test_container_action_uses_current_id_after_recreate(hass):
    entry, client = await _setup(
        hass, make_client(containers=[container("plex", state="exited")]), enable_plex=True
    )
    client.get_containers.return_value = [container("plex", state="exited", cid="new-id")]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    await _call(hass, "switch", "turn_on", "switch.plex_running")
    client.container_action.assert_awaited_once_with("1", "new-id", "start")


async def test_container_gone_at_call_time_raises_without_api_call(hass):
    entry, client = await _setup(
        hass, make_client(containers=[container("plex", state="exited")]), enable_plex=True
    )
    coordinator = entry.runtime_data.environments["1"]
    # Vanishes between the last update and the call (no listener update yet).
    coordinator.data = replace(coordinator.data, containers={})
    # The service layer would skip an unavailable entity, so call the entity itself:
    # this is the race where the container vanishes right after the availability check.
    entity = hass.data["entity_components"]["switch"].get_entity("switch.plex_running")
    with pytest.raises(HomeAssistantError) as exc:
        await entity.async_turn_on()
    assert exc.value.translation_key == "action_failed"
    client.container_action.assert_not_awaited()


async def test_refresh_after_successful_action(hass):
    entry, client = await _setup(hass)
    coordinator = entry.runtime_data.environments["1"]
    before = client.get_stacks.await_count
    await _call(hass, "switch", "turn_off", "switch.media_running")
    await hass.async_block_till_done(wait_background_tasks=True)
    # Debounced request: wait for the cooldown timer to fire.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert client.get_stacks.await_count > before
    assert coordinator.last_update_success


async def test_container_action_refreshes_stacks_when_in_stack(hass):
    entry, client = await _setup(
        hass, make_client(containers=[container("plex", state="exited")]), enable_plex=True
    )
    coordinator = entry.runtime_data.environments["1"]
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_request_stacks_refresh = AsyncMock()
    await _call(hass, "switch", "turn_on", "switch.plex_running")
    coordinator.async_request_refresh.assert_awaited_once()
    coordinator.async_request_stacks_refresh.assert_awaited_once()


async def test_container_action_without_stack_skips_stacks_refresh(hass):
    entry, client = await _setup(
        hass,
        make_client(containers=[container("plex", state="exited", stack=None)]),
        enable_plex=True,
    )
    coordinator = entry.runtime_data.environments["1"]
    coordinator.async_request_refresh = AsyncMock()
    coordinator.async_request_stacks_refresh = AsyncMock()
    await _call(hass, "switch", "turn_on", "switch.plex_running")
    coordinator.async_request_refresh.assert_awaited_once()
    coordinator.async_request_stacks_refresh.assert_not_awaited()


async def test_protected_after_refresh_refuses_actions(hass):
    entry, client = await _setup(hass, enable_plex=True)
    coordinator = entry.runtime_data.environments["1"]
    data = coordinator.data
    # Protected between the last availability check and the call.
    coordinator.data = replace(
        data,
        stacks={"media": replace(data.stacks["media"], protected=True)},
        containers={"plex": replace(data.containers["plex"], protected=True)},
    )
    components = hass.data["entity_components"]
    sw, bt = components["switch"], components["button"]
    for call in (
        sw.get_entity("switch.media_running").async_turn_on(),
        sw.get_entity("switch.media_running").async_turn_off(),
        sw.get_entity("switch.plex_running").async_turn_on(),
        sw.get_entity("switch.plex_running").async_turn_off(),
        bt.get_entity("button.media_restart").async_press(),
        bt.get_entity("button.plex_restart").async_press(),
    ):
        with pytest.raises(HomeAssistantError) as exc:
            await call
        assert exc.value.translation_key == "action_failed"
    assert client.stack_action.await_count == 0
    assert client.container_action.await_count == 0


async def test_protected_after_real_refresh_makes_entities_unavailable(hass):
    entry, client = await _setup(hass)
    client.get_stacks.return_value = [replace(stack(), protected=True)]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("switch.media_running").state == "unavailable"
    assert hass.states.get("button.media_restart").state == "unavailable"


async def test_stack_gone_at_call_time_raises_without_api_call(hass):
    entry, client = await _setup(hass)
    coordinator = entry.runtime_data.environments["1"]
    coordinator.data = replace(coordinator.data, stacks={})
    components = hass.data["entity_components"]
    for call in (
        components["switch"].get_entity("switch.media_running").async_turn_off(),
        components["button"].get_entity("button.media_restart").async_press(),
    ):
        with pytest.raises(HomeAssistantError) as exc:
            await call
        assert exc.value.translation_key == "action_failed"
    client.stack_action.assert_not_awaited()
