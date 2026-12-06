"""Tests for the restart buttons."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import ApprovalHold
from tests._setup import container, make_client, make_entry, pre_enable, result, setup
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
