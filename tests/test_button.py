"""Tests for the restart buttons."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import ApprovalHold
from custom_components.mcharbor.button import is_home_assistant
from custom_components.mcharbor.const import DOMAIN
from tests._setup import IID, container, make_client, make_entry, pre_enable, result, setup
from tests.test_switch import MANAGE

HOLD = ApprovalHold(
    approval_id="appr-2", category="stack", required_approvers=1,
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
)


async def _setup(hass, client=None, enable_plex=False):
    client = client or make_client()
    entry = make_entry()
    entry.add_to_hass(hass)
    if enable_plex:
        pre_enable(hass, entry, "button", "1_container_plex_restart", "plex_restart")
    await setup(hass, entry, client, validation=result(perms=MANAGE))
    return entry, client


async def _press(hass, entity_id):
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)


async def test_stack_restart_button(hass):
    _, client = await _setup(hass)
    await _press(hass, "button.media_restart")
    client.stack_action.assert_awaited_once_with("1", "media", "restart")


async def test_container_restart_button_uses_current_id(hass):
    entry, client = await _setup(hass, enable_plex=True)
    client.get_containers.return_value = [container("plex", cid="recreated")]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    await _press(hass, "button.plex_restart")
    client.container_action.assert_awaited_once_with("1", "recreated", "restart")


async def test_button_permission_error(hass):
    _, client = await _setup(hass)
    client.stack_action.side_effect = McHarborPermissionError("x", permission="stacks.manage")
    with pytest.raises(HomeAssistantError) as exc:
        await _press(hass, "button.media_restart")
    assert exc.value.translation_key == "permission_denied"
    assert exc.value.translation_placeholders == {"permission": "stacks.manage"}


async def test_button_failure_not_retried(hass):
    _, client = await _setup(hass)
    client.stack_action.side_effect = McHarborApiError("boom", 500)
    with pytest.raises(HomeAssistantError) as exc:
        await _press(hass, "button.media_restart")
    assert exc.value.translation_key == "action_failed"
    assert client.stack_action.await_count == 1


async def test_button_approval_tracked(hass):
    entry, client = await _setup(hass)
    client.stack_action.side_effect = McHarborApprovalRequired(HOLD)
    with patch.object(entry.runtime_data.approvals, "track") as track:
        await _press(hass, "button.media_restart")
    args, kwargs = track.call_args
    assert args == (HOLD,)
    assert kwargs["label"] == "Restart stack media"
    assert kwargs["entity_id"] == "button.media_restart"


async def test_container_button_gone_raises_without_api_call(hass):
    from dataclasses import replace

    entry, client = await _setup(hass, enable_plex=True)
    coordinator = entry.runtime_data.environments["1"]
    coordinator.data = replace(coordinator.data, containers={})
    entity = hass.data["entity_components"]["button"].get_entity("button.plex_restart")
    with pytest.raises(HomeAssistantError) as exc:
        await entity.async_press()
    assert exc.value.translation_key == "action_failed"
    client.container_action.assert_not_awaited()


# ---- environment: start, stop, restart all ------------------------------------


async def _setup_env(hass, containers, *actions):
    client = make_client(containers=containers)
    entry = make_entry()
    entry.add_to_hass(hass)
    for action in actions:
        pre_enable(
            hass, entry, "button", f"1_{action}_all_containers", f"local_{action}_all_containers"
        )
    await setup(hass, entry, client, validation=result(perms=MANAGE))
    return entry, client


def _acted(client):
    return sorted((c.args[1], c.args[2]) for c in client.container_action.await_args_list)


async def test_environment_buttons_disabled_by_default(hass):
    await _setup(hass)
    registry = er.async_get(hass)
    for action in ("start", "stop", "restart"):
        entity_id = registry.async_get_entity_id(
            "button", DOMAIN, f"{IID}_1_{action}_all_containers"
        )
        assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_no_environment_buttons_without_containers_manage(hass):
    await setup(hass, make_entry(), make_client())
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_1_stop_all_containers") is None


ALL = [
    container("web"),
    container("db", state="exited"),
    container("new", state="created", stack=None),
    container("held", state="paused"),
    container("guard", protected=True),
    container("homeassistant", image="ghcr.io/home-assistant/home-assistant:stable", stack=None),
]


async def test_start_all_starts_stopped_containers(hass):
    _, client = await _setup_env(hass, ALL, "start")
    await _press(hass, "button.local_start_all_containers")
    assert _acted(client) == [("id-db", "start"), ("id-new", "start")]


async def test_stop_all_skips_protected_and_home_assistant(hass):
    _, client = await _setup_env(hass, ALL, "stop")
    await _press(hass, "button.local_stop_all_containers")
    assert _acted(client) == [("id-held", "stop"), ("id-web", "stop")]


async def test_restart_all_restarts_running_containers(hass):
    _, client = await _setup_env(hass, ALL, "restart")
    await _press(hass, "button.local_restart_all_containers")
    assert _acted(client) == [("id-web", "restart")]


async def test_bulk_failure_continues_and_names_failed(hass):
    containers = [container("a"), container("b"), container("c")]
    _, client = await _setup_env(hass, containers, "restart")

    async def action(env_id, cid, act):
        if cid == "id-b":
            raise McHarborApiError("boom", 500)

    client.container_action.side_effect = action
    with pytest.raises(HomeAssistantError) as exc:
        await _press(hass, "button.local_restart_all_containers")
    assert exc.value.translation_key == "bulk_action_failed"
    assert exc.value.translation_placeholders == {"failed": "1", "total": "3", "containers": "b"}
    assert client.container_action.await_count == 3


async def test_bulk_permission_error_raised_as_is(hass):
    _, client = await _setup_env(hass, [container("a"), container("b")], "stop")
    client.container_action.side_effect = McHarborPermissionError(
        "x", permission="containers.manage"
    )
    with pytest.raises(HomeAssistantError) as exc:
        await _press(hass, "button.local_stop_all_containers")
    assert exc.value.translation_key == "permission_denied"


async def test_bulk_nothing_to_do(hass):
    _, client = await _setup_env(hass, [container("a", state="exited")], "stop")
    await _press(hass, "button.local_stop_all_containers")
    client.container_action.assert_not_awaited()


@pytest.mark.parametrize(
    ("image", "is_ha"),
    [
        ("ghcr.io/home-assistant/home-assistant:stable", True),
        ("homeassistant/home-assistant@sha256:abc", True),
        ("lscr.io/linuxserver/homeassistant:latest", True),
        ("nginx:latest", False),
        ("registry:5000/home-assistant-backup:1", False),
    ],
)
def test_is_home_assistant(image, is_ha):
    assert is_home_assistant(container("x", image=image)) is is_ha
