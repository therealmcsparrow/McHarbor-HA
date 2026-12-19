"""Tests for the alerts event entity."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.mcharbor.api.errors import (
    McHarborApprovalRequired,
    McHarborConnectionError,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import AlertEvent, Approval, ApprovalHold
from custom_components.mcharbor.const import CONF_FEATURES, EVENT_ALERT, EVENT_APPROVAL
from tests._setup import NARROW, make_client, make_entry, patched, result, setup

ALERTS = replace(NARROW, permissions=NARROW.permissions | {"alerts.view"})
ACKER = replace(ALERTS, permissions=ALERTS.permissions | {"alerts.acknowledge"})
ENTITY = "event.local_alerts"


def alert(aid="a1", env_id="1", subject_id="c1", **extra) -> AlertEvent:
    return AlertEvent(
        id=aid,
        alert_id="rule-1",
        alert_name=extra.get("name", "High CPU"),
        environment_id=env_id,
        subject_name="plex",
        state="firing",
        severity="critical",
        message="CPU 99%",
        created_at="2026-12-05T10:00:00Z",
        subject_id=subject_id,
    )


async def _setup(hass, alerts=(), perms=ALERTS, **options):
    client = make_client()
    client.get_firing_alerts.return_value = list(alerts)
    entry = make_entry(**options)
    await setup(hass, entry, client, validation=result(perms=perms))
    await hass.async_block_till_done()
    return entry, client


async def _refresh(hass, entry, client, alerts):
    client.get_firing_alerts.return_value = list(alerts)
    await entry.runtime_data.alerts.async_refresh()
    await hass.async_block_till_done()


async def test_alert_firing_then_resolved(hass):
    entry, client = await _setup(hass)
    assert hass.states.get(ENTITY).attributes["event_types"] == ["firing", "resolved"]

    await _refresh(hass, entry, client, [alert()])
    attrs = hass.states.get(ENTITY).attributes
    assert attrs["event_type"] == "firing"
    assert attrs["alert"] == "a1"
    assert attrs["alert_name"] == "High CPU"
    assert attrs["severity"] == "critical"
    assert attrs["subject"] == "plex"
    assert attrs["message"] == "CPU 99%"
    assert attrs["can_acknowledge"] is False  # alert_ack is off by default

    await _refresh(hass, entry, client, [])
    attrs = hass.states.get(ENTITY).attributes
    assert attrs["event_type"] == "resolved"
    assert attrs["alert"] == "a1"
    assert attrs["can_acknowledge"] is False


async def test_first_load_triggers_no_event(hass):
    await _setup(hass, [alert()])
    assert hass.states.get(ENTITY).attributes["event_type"] is None


async def test_alert_of_another_environment_is_not_shown(hass):
    entry, client = await _setup(hass)
    await _refresh(hass, entry, client, [alert(env_id=None)])
    assert hass.states.get(ENTITY).attributes["event_type"] is None


async def test_can_acknowledge_when_alert_ack_on(hass):
    entry, client = await _setup(
        hass, perms=ACKER, **{CONF_FEATURES: {"alert_ack": True}}
    )
    await _refresh(hass, entry, client, [alert()])
    assert hass.states.get(ENTITY).attributes["can_acknowledge"] is True


async def test_alert_without_subject_cannot_ack(hass):
    entry, client = await _setup(
        hass, perms=ACKER, **{CONF_FEATURES: {"alert_ack": True}}
    )
    await _refresh(hass, entry, client, [alert(subject_id=None)])
    attrs = hass.states.get(ENTITY).attributes
    assert attrs["event_type"] == "firing"
    assert attrs["can_acknowledge"] is False


async def test_bus_event_unchanged(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    entry, client = await _setup(hass)
    await _refresh(hass, entry, client, [alert()])
    assert [e.data["state"] for e in events] == ["firing"]
    assert set(events[0].data) == {
        "alert_name",
        "severity",
        "environment",
        "subject",
        "message",
        "state",
        "url",
    }


async def test_no_entity_when_alerts_feature_off(hass):
    entry, _ = await _setup(hass, **{CONF_FEATURES: {"alerts": False}})
    assert er.async_get(hass).async_get("event.local_alerts") is None
    assert entry.runtime_data.alerts is None


# ---- approvals --------------------------------------------------------------------------

APPROVER = replace(NARROW, permissions=NARROW.permissions | {"approvals.view"})
APPROVALS = "event.mcharbor_approvals"
EXPIRES = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)


def approval(status="pending", aid="ap1", **extra) -> Approval:
    base = {
        "id": aid,
        "status": status,
        "category": "stacks",
        "environment_id": "1",
        "method": "POST",
        "path": "/api/stacks/media/stop",
        "resource_name": "media",
        "expires_at": EXPIRES,
        "result_status": None,
        "result_code": "",
        "requester_id": "u1",
        "requester_name": "Alice",
    }
    base.update(extra)
    return Approval(**base)


async def _setup_approvals(hass, pending=(), perms=APPROVER, **options):
    client = make_client()
    client.get_approvals.return_value = list(pending)
    entry = make_entry(**options)
    await setup(hass, entry, client, validation=result(perms=perms))
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry, client


async def _poll(hass, entry, client, pending, left=None):
    client.get_approvals.return_value = list(pending)
    if left is not None:
        client.get_approval.return_value = left
    await entry.runtime_data.approvals_feed.async_refresh()
    await hass.async_block_till_done()


async def test_requested_then_approved(hass):
    entry, client = await _setup_approvals(hass)
    state = hass.states.get(APPROVALS)
    assert state.attributes["event_types"] == [
        "requested", "approved", "denied", "expired", "cancelled", "executed",
    ]
    feed = entry.runtime_data.approvals_feed
    assert feed.update_interval == timedelta(seconds=30)

    await _poll(hass, entry, client, [approval()])
    attrs = hass.states.get(APPROVALS).attributes
    assert attrs["event_type"] == "requested"
    assert attrs["approval"] == "ap1"
    assert attrs["category"] == "stacks"
    assert attrs["resource"] == "media"
    assert attrs["requester"] == "Alice"
    assert attrs["environment"] == "Local"
    assert attrs["expires_at"] == EXPIRES.isoformat()
    assert set(feed.pending) == {"ap1"}

    await _poll(hass, entry, client, [], left=approval("approved"))
    assert hass.states.get(APPROVALS).attributes["event_type"] == "approved"
    assert feed.pending == {}

    # Approved is not the end: the later execution is announced too, once.
    await _poll(hass, entry, client, [], left=approval("executed"))
    assert hass.states.get(APPROVALS).attributes["event_type"] == "executed"
    client.get_approval.reset_mock()
    await _poll(hass, entry, client, [])
    client.get_approval.assert_not_awaited()


@pytest.mark.parametrize("status", ["denied", "expired", "cancelled"])
async def test_terminal_statuses_fire_once(hass, status):
    entry, client = await _setup_approvals(hass)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval(status))
    assert hass.states.get(APPROVALS).attributes["event_type"] == status
    client.get_approval.reset_mock()
    await _poll(hass, entry, client, [])
    client.get_approval.assert_not_awaited()


def _record(entry) -> list[str]:
    """Every event type the coordinator announces from now on."""
    seen: list[str] = []
    entry.runtime_data.approvals_feed.async_add_transition_listener(
        lambda _approval, event_type: seen.append(event_type)
    )
    return seen


async def test_unknown_status_not_fired(hass):
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    await _poll(hass, entry, client, [approval()])
    assert seen == ["requested"]

    # An unknown status is never fired, and it is dropped: not asked about again.
    await _poll(hass, entry, client, [], left=approval("teleported"))
    assert seen == ["requested"]
    client.get_approval.reset_mock()
    await _poll(hass, entry, client, [])
    client.get_approval.assert_not_awaited()
    assert seen == ["requested"]


async def test_executing_alone_fires_nothing(hass):
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval("executing"))
    await _poll(hass, entry, client, [], left=approval("executing"))
    assert "executing" not in seen
    assert seen == ["requested", "approved"]


async def test_executing_after_pending_fires_approved(hass):
    """`executing` is only reachable after approval, so it announces `approved` (once)."""
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval("executing"))
    assert seen == ["requested", "approved"]
    await _poll(hass, entry, client, [], left=approval("executing"))
    assert seen == ["requested", "approved"]


def _feed_key(entry) -> str:
    return f"mcharbor_approvals_feed_{entry.entry_id}"


async def test_outcome_after_a_reload_still_fires(hass, hass_storage):
    entry, client = await _setup_approvals(hass)
    await _poll(hass, entry, client, [approval()])
    assert hass.states.get(APPROVALS).attributes["event_type"] == "requested"
    assert "ap1" in hass_storage[_feed_key(entry)]["data"]["open"]

    # It is decided while Home Assistant reloads: the new feed has never seen it pending.
    client.get_approvals.return_value = []
    client.get_approval.return_value = approval("approved")
    with patched(client, validation=result(perms=APPROVER)):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(APPROVALS).attributes["event_type"] == "approved"
    assert hass.states.get(APPROVALS).attributes["approval"] == "ap1"


async def test_turning_approvals_off_forgets_open_requests(hass, hass_storage):
    entry, client = await _setup_approvals(hass)
    await _poll(hass, entry, client, [approval()])
    assert "ap1" in hass_storage[_feed_key(entry)]["data"]["open"]

    async def reload_with(approvals: bool):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_FEATURES: {"approvals": approvals}}
        )
        with patched(client, validation=result(perms=APPROVER)):
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done(wait_background_tasks=True)

    # Turned off; the request is decided while it is off.
    client.get_approvals.return_value = []
    await reload_with(False)
    assert entry.runtime_data.approvals_feed is None
    assert hass_storage.get(_feed_key(entry), {}).get("data", {}).get("open", {}) == {}

    # Turned on again: nothing is looked up, nothing fires.
    client.get_approval.return_value = approval("approved")
    client.get_approval.reset_mock()
    await reload_with(True)
    seen = _record(entry)
    await _poll(hass, entry, client, [])
    assert seen == []
    client.get_approval.assert_not_awaited()
    assert entry.runtime_data.approvals_feed.pending == {}


async def test_a_finished_request_leaves_the_store(hass, hass_storage):
    entry, client = await _setup_approvals(hass)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval("denied"))
    assert hass_storage[_feed_key(entry)]["data"]["open"] == {}


async def test_removing_the_entry_deletes_the_feed_store(hass, hass_storage):
    entry, client = await _setup_approvals(hass)
    await _poll(hass, entry, client, [approval()])
    assert _feed_key(entry) in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _feed_key(entry) not in hass_storage


async def test_giving_up_tells_listeners_and_fires_no_transition(hass):
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    gave_up: list[str] = []
    feed = entry.runtime_data.approvals_feed
    feed.async_add_gave_up_listener(gave_up.append)
    await _poll(hass, entry, client, [approval()])
    client.get_approval.side_effect = McHarborConnectionError("down")
    for _ in range(4):
        await _poll(hass, entry, client, [])
    assert gave_up == []
    await _poll(hass, entry, client, [])
    assert gave_up == ["ap1"]
    assert seen == ["requested"]  # no outcome word fits an unknown outcome


async def test_pending_to_executed_fires_approved_first(hass):
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval("executed"))
    assert seen == ["requested", "approved", "executed"]


async def test_pending_to_executing_to_executed_fires_each_once(hass):
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval("executing"))
    await _poll(hass, entry, client, [], left=approval("executed"))
    assert seen == ["requested", "approved", "executed"]


async def test_approved_then_executed_does_not_repeat_approved(hass):
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval("approved"))
    await _poll(hass, entry, client, [], left=approval("executed"))
    assert seen == ["requested", "approved", "executed"]


async def test_repeated_polls_fire_each_event_once(hass):
    entry, client = await _setup_approvals(hass)
    seen = _record(entry)
    await _poll(hass, entry, client, [approval()])
    for _ in range(3):
        await _poll(hass, entry, client, [], left=approval("approved"))
    assert seen == ["requested", "approved"]
    await _poll(hass, entry, client, [], left=approval("executed"))
    await _poll(hass, entry, client, [], left=approval("executed"))
    assert seen == ["requested", "approved", "executed"]


async def test_executing_then_executed_fires_executed(hass):
    entry, client = await _setup_approvals(hass)
    await _poll(hass, entry, client, [approval()])
    await _poll(hass, entry, client, [], left=approval("executing"))
    await _poll(hass, entry, client, [], left=approval("executed"))
    assert hass.states.get(APPROVALS).attributes["event_type"] == "executed"


async def test_first_load_triggers_no_approval_event(hass):
    entry, _ = await _setup_approvals(hass, [approval()])
    assert hass.states.get(APPROVALS).attributes["event_type"] is None
    assert set(entry.runtime_data.approvals_feed.pending) == {"ap1"}


async def test_lookup_failure_is_retried(hass):
    entry, client = await _setup_approvals(hass)
    await _poll(hass, entry, client, [approval()])
    client.get_approval.side_effect = McHarborConnectionError("down")
    await _poll(hass, entry, client, [])
    assert hass.states.get(APPROVALS).attributes["event_type"] == "requested"
    client.get_approval.side_effect = None
    await _poll(hass, entry, client, [], left=approval("denied"))
    assert hass.states.get(APPROVALS).attributes["event_type"] == "denied"


async def test_approvals_403_stops_polling(hass):
    entry, client = await _setup_approvals(hass)
    client.get_approvals.side_effect = McHarborPermissionError("no")
    feed = entry.runtime_data.approvals_feed
    await feed.async_refresh()
    assert feed.stopped
    client.get_approvals.reset_mock()
    await feed.async_refresh()
    client.get_approvals.assert_not_awaited()
    assert entry.state is ConfigEntryState.LOADED


async def test_existing_approval_bus_event_unchanged(hass):
    perms = replace(
        APPROVER,
        permissions=APPROVER.permissions | {"stacks.manage", "containers.manage"},
    )
    entry, client = await _setup_approvals(hass, perms=perms)
    events = async_capture_events(hass, EVENT_APPROVAL)
    client.stack_action.side_effect = McHarborApprovalRequired(
        ApprovalHold(
            approval_id="ap1", category="stack", required_approvers=1, expires_at=EXPIRES
        )
    )
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.media_running"}, blocking=True
    )
    await hass.async_block_till_done()
    assert [e.data for e in events] == [
        {
            "approval_id": "ap1",
            "state": "pending",
            "action": "Stop stack media",
            "entity_id": "switch.media_running",
        }
    ]
    # The event entity is independent of the tracker: nothing was announced by it.
    assert hass.states.get(APPROVALS).attributes["event_type"] is None


async def test_no_approvals_entity_without_permission(hass):
    entry, client = await _setup_approvals(hass, perms=NARROW)
    assert er.async_get(hass).async_get(APPROVALS) is None
    assert entry.runtime_data.approvals_feed is None
    client.get_approvals.assert_not_awaited()


async def test_no_approvals_entity_when_feature_off(hass):
    entry, client = await _setup_approvals(hass, **{CONF_FEATURES: {"approvals": False}})
    assert er.async_get(hass).async_get(APPROVALS) is None
    assert entry.runtime_data.approvals_feed is None
    client.get_approvals.assert_not_awaited()


async def test_approvals_entity_removed_on_unload_cleanly(hass):
    entry, _ = await _setup_approvals(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
