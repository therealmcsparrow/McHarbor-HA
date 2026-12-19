"""Tests for the approval tracker."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
    async_get_persistent_notifications,
)

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborConnectionError,
)
from custom_components.mcharbor.api.models import Approval, ApprovalHold, Permissions
from custom_components.mcharbor.approvals import (
    MSG_APPROVED_MANUAL,
    _clean,
)
from custom_components.mcharbor.const import EVENT_APPROVAL
from tests._setup import make_client, make_entry, result, setup

MANAGE = Permissions(
    permissions=frozenset(
        {"environments.view", "containers.view", "stacks.view", "stacks.manage",
         "containers.manage", "events.view", "account.self.manage"}
    ),
    wildcard=False,
)
NO_SELF = replace(MANAGE, permissions=MANAGE.permissions - {"account.self.manage"})
NID = "mcharbor_approval_appr-1"
SWITCH = "switch.media_running"


def _hold(expires=None) -> ApprovalHold:
    return ApprovalHold(
        approval_id="appr-1",
        category="stack",
        required_approvers=1,
        expires_at=expires or datetime(2030, 1, 1, tzinfo=UTC),
    )


def _approval(status, expires=None, **kw) -> Approval:
    base = {
        "id": "appr-1",
        "status": status,
        "category": "stacks",
        "environment_id": "1",
        "method": "POST",
        "path": "/api/stacks/media/stop",
        "resource_name": "media",
        "expires_at": expires or datetime(2030, 1, 1, tzinfo=UTC),
        "result_status": None,
        "result_code": "",
    }
    base.update(kw)
    return Approval(**base)


def _key(entry) -> str:
    return f"mcharbor_approvals_{entry.entry_id}"


def _seed(hass_storage, entry, ids) -> None:
    hass_storage[_key(entry)] = {
        "version": 1, "minor_version": 1, "key": _key(entry), "data": {"ids": list(ids)},
    }


def _stored(hass_storage, entry) -> list[str]:
    return hass_storage[_key(entry)]["data"]["ids"]


def _own(entry, *ids) -> None:
    """Mark ids as created by HA after setup (setup's own resume already pruned storage)."""
    entry.runtime_data.approvals._owned.update(ids)


async def _setup(hass, perms=MANAGE, owned=(), hass_storage=None, listing=None):
    client = make_client()
    client.get_my_approvals.return_value = []
    if listing is not None:
        client.get_my_approvals.side_effect = listing
    client.get_approval.return_value = _approval("pending")
    entry = make_entry()
    if owned:
        _seed(hass_storage, entry, owned)
    await setup(hass, entry, client, validation=result(perms=perms))
    return entry, client


async def _hold_action(hass, client, hold=None):
    client.stack_action.side_effect = McHarborApprovalRequired(hold or _hold())
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    await hass.async_block_till_done()


async def _tick(hass, freezer, seconds=31):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def _pending_attr(hass):
    return hass.states.get(SWITCH).attributes.get("pending_approval")


async def test_hold_creates_notification_event_and_attribute(hass):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    await _hold_action(hass, client)
    note = async_get_persistent_notifications(hass)[NID]
    assert "Stop stack media" in note["message"]
    assert "is waiting for approval in McHarbor" in note["message"]
    assert "http://mcharbor.local/oncall/approvals" in note["message"]
    assert [e.data for e in events] == [
        {"approval_id": "appr-1", "state": "pending", "action": "Stop stack media",
         "entity_id": SWITCH}
    ]
    assert _pending_attr(hass) == "appr-1"
    assert entry.runtime_data.approvals.pending_for(SWITCH) == "appr-1"
    assert client.stack_action.await_count == 1


async def test_approved_with_self_manage_executes_then_executed_clears(hass, freezer):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved")
    await _tick(hass, freezer)
    client.execute_approval.assert_awaited_once_with("appr-1")
    assert NID in async_get_persistent_notifications(hass)
    client.get_approval.return_value = _approval("executed", result_status=200)
    client.get_environments.reset_mock()
    await _tick(hass, freezer)
    assert NID not in async_get_persistent_notifications(hass)
    assert events[-1].data["state"] == "executed"
    assert _pending_attr(hass) is None
    assert client.get_environments.await_count >= 1  # coordinator refreshed
    client.execute_approval.assert_awaited_once()
    # polling ended
    client.get_approval.reset_mock()
    await _tick(hass, freezer)
    client.get_approval.assert_not_awaited()


async def test_execute_does_not_repeat_while_executing(hass, freezer):
    entry, client = await _setup(hass)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved")
    await _tick(hass, freezer)
    client.get_approval.return_value = _approval("executing")
    await _tick(hass, freezer)
    client.get_approval.return_value = _approval("approved")
    await _tick(hass, freezer)
    client.execute_approval.assert_awaited_once()


async def test_execute_failure_reports_failed_and_stops(hass, freezer):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved")
    client.execute_approval.side_effect = McHarborApiError("approved action failed", 500, None)
    await _tick(hass, freezer)
    note = async_get_persistent_notifications(hass)[NID]
    assert "failed" in note["message"].lower()
    assert events[-1].data["state"] == "failed"
    assert _pending_attr(hass) is None
    client.get_approval.reset_mock()
    await _tick(hass, freezer)
    client.get_approval.assert_not_awaited()
    client.execute_approval.assert_awaited_once()


async def test_approved_without_self_manage_tells_user(hass, freezer):
    entry, client = await _setup(hass, perms=NO_SELF)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved")
    await _tick(hass, freezer)
    client.execute_approval.assert_not_awaited()
    assert MSG_APPROVED_MANUAL in async_get_persistent_notifications(hass)[NID]["message"]
    client.get_approval.reset_mock()
    await _tick(hass, freezer)
    client.get_approval.assert_not_awaited()


async def test_approved_with_approvals_run_executes(hass, freezer):
    narrow = replace(NO_SELF, permissions=NO_SELF.permissions | {"approvals.run"})
    entry, client = await _setup(hass, perms=narrow)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved")
    await _tick(hass, freezer)
    client.execute_approval.assert_awaited_once_with("appr-1")


@pytest.mark.parametrize("state", ["denied", "expired", "cancelled"])
async def test_denied_updates_notification_and_fires_event(hass, freezer, state):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval(state)
    await _tick(hass, freezer)
    assert state in async_get_persistent_notifications(hass)[NID]["message"].lower()
    assert events[-1].data == {
        "approval_id": "appr-1", "state": state, "action": "Stop stack media",
        "entity_id": SWITCH,
    }
    assert _pending_attr(hass) is None
    client.get_approval.reset_mock()
    await _tick(hass, freezer)
    client.get_approval.assert_not_awaited()


async def test_expires_at_stops_polling(hass, freezer):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    expires = dt_util.utcnow() + timedelta(seconds=45)
    client.get_approval.return_value = _approval("pending", expires=expires)
    await _hold_action(hass, client, _hold(expires))
    await _tick(hass, freezer)  # t=31: still pending
    assert events[-1].data["state"] == "pending"
    await _tick(hass, freezer)  # t=62: past expiry
    assert events[-1].data["state"] == "expired"
    assert _pending_attr(hass) is None
    client.get_approval.reset_mock()
    await _tick(hass, freezer)
    client.get_approval.assert_not_awaited()


async def test_resume_on_start_recreates_tracking(hass, freezer):
    entry, client = await _setup(hass)
    _own(entry, "appr-1", "appr-2")
    client.get_my_approvals.side_effect = lambda status: (
        [_approval("pending")] if status == "pending" else
        [_approval("approved", id="appr-2", resource_name="media\nx")]
    )
    client.get_my_approvals.reset_mock()  # setup already resumed once, in the background
    await entry.runtime_data.approvals.resume()
    await hass.async_block_till_done()
    assert [c.args for c in client.get_my_approvals.await_args_list] == [
        ("pending",), ("approved",)]
    notes = async_get_persistent_notifications(hass)
    assert "POST media" in notes[NID]["message"]
    appr2 = notes["mcharbor_approval_appr-2"]["message"]
    assert MSG_APPROVED_MANUAL in appr2
    assert "\n" not in appr2.split("\n\n")[0]
    assert entry.runtime_data.approvals.pending_for(SWITCH) == "appr-1"
    assert _pending_attr(hass) == "appr-1"
    client.get_approval.return_value = _approval("executed")
    await _tick(hass, freezer)
    assert NID not in async_get_persistent_notifications(hass)
    assert _pending_attr(hass) is None


async def test_resume_unknown_path_has_no_entity(hass):
    entry, client = await _setup(hass)
    _own(entry, "appr-1")
    client.get_my_approvals.side_effect = lambda status: (
        [_approval("pending", path="/api/other/x")] if status == "pending" else []
    )
    await entry.runtime_data.approvals.resume()
    await hass.async_block_till_done()
    assert NID in async_get_persistent_notifications(hass)
    assert _pending_attr(hass) is None


async def test_resume_error_is_swallowed(hass, hass_storage):
    entry, client = await _setup(hass, owned=["appr-1"], hass_storage=hass_storage)
    client.get_my_approvals.side_effect = McHarborConnectionError("down")
    await entry.runtime_data.approvals.resume()
    assert async_get_persistent_notifications(hass) == {}


async def test_poll_error_does_not_resend_action(hass, freezer, caplog):
    entry, client = await _setup(hass)
    await _hold_action(hass, client)
    client.get_approval.side_effect = McHarborConnectionError("secret-key-123 down")
    await _tick(hass, freezer)
    await _tick(hass, freezer)
    assert client.get_approval.await_count == 2
    assert client.stack_action.await_count == 1
    client.execute_approval.assert_not_awaited()
    assert caplog.text.count("Polling approval") == 1
    assert "secret-key-123" not in caplog.text
    # still polling: recovery is noticed
    client.get_approval.side_effect = None
    client.get_approval.return_value = _approval("denied")
    await _tick(hass, freezer)
    assert _pending_attr(hass) is None


async def test_poll_error_after_approved_does_not_execute_twice(hass, freezer):
    entry, client = await _setup(hass)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved")
    await _tick(hass, freezer)
    client.execute_approval.assert_awaited_once_with("appr-1")
    client.get_approval.return_value = _approval("executing")
    await _tick(hass, freezer)
    client.get_approval.side_effect = McHarborConnectionError("down")
    await _tick(hass, freezer)
    client.get_approval.side_effect = None
    client.get_approval.return_value = _approval("approved")  # server not caught up yet
    await _tick(hass, freezer)
    await _tick(hass, freezer)
    client.execute_approval.assert_awaited_once()


async def test_unload_cancels_polls(hass, freezer):
    entry, client = await _setup(hass)
    await _hold_action(hass, client)
    tracker = entry.runtime_data.approvals
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    client.get_approval.reset_mock()
    await _tick(hass, freezer)
    client.get_approval.assert_not_awaited()
    assert tracker.pending_for(SWITCH) is None


async def test_notification_text_is_sanitized(hass):
    entry, client = await _setup(hass)
    label = "Stop [x](http://evil) *b*\n# head " + "A" * 300
    entry.runtime_data.approvals.track(
        _hold(), label=label, entity_id=None, coordinator=entry.runtime_data.environments["1"]
    )
    await hass.async_block_till_done()
    msg = async_get_persistent_notifications(hass)[NID]["message"]
    assert "\n# head" not in msg
    assert "[x](http" not in msg
    assert "\\[x\\]\\(http" in msg
    assert "A" * 101 not in msg
    with patch("custom_components.mcharbor.approvals.MAX_TEXT", 5):
        assert _clean("abcdefgh\nij") == "abcde"


async def test_resume_approved_never_executes(hass, freezer):
    entry, client = await _setup(hass)
    _own(entry, "appr-1")
    events = async_capture_events(hass, EVENT_APPROVAL)
    client.get_my_approvals.side_effect = lambda status: (
        [_approval("approved")] if status == "approved" else []
    )
    client.get_my_approvals.reset_mock()
    await entry.runtime_data.approvals.resume()
    await hass.async_block_till_done()
    note = async_get_persistent_notifications(hass)[NID]["message"]
    assert MSG_APPROVED_MANUAL in note
    assert "waiting for approval" not in note
    assert events == []
    assert _pending_attr(hass) is None
    client.get_approval.return_value = _approval("approved")
    await _tick(hass, freezer)
    client.execute_approval.assert_not_awaited()
    client.get_approval.assert_not_awaited()


async def test_duplicate_track_ignored(hass, freezer):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("denied")
    await _tick(hass, freezer)
    count = len(events)
    tracker = entry.runtime_data.approvals
    coordinator = entry.runtime_data.environments["1"]
    tracker.track(_hold(), label="again", entity_id=SWITCH, coordinator=coordinator)
    await hass.async_block_till_done()
    assert len(events) == count
    assert _pending_attr(hass) is None
    assert "again" not in async_get_persistent_notifications(hass)[NID]["message"]


async def test_resume_skips_finished(hass, freezer):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("executed")
    await _tick(hass, freezer)
    count = len(events)
    client.get_my_approvals.side_effect = lambda status: (
        [_approval("pending")] if status == "pending" else []
    )
    await entry.runtime_data.approvals.resume()
    await hass.async_block_till_done()
    assert len(events) == count
    assert NID not in async_get_persistent_notifications(hass)
    assert _pending_attr(hass) is None


async def test_poll_error_then_expiry_not_assumed(hass, freezer):
    """After a failed poll the last known status decides; an approved row never expires."""
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    expires = dt_util.utcnow() + timedelta(seconds=45)
    client.get_approval.return_value = _approval("approved", expires=expires)
    await _hold_action(hass, client, _hold(expires))
    client.execute_approval.side_effect = None
    await _tick(hass, freezer)  # approved -> executed once, keeps polling
    client.get_approval.side_effect = McHarborConnectionError("down")
    await _tick(hass, freezer)  # past expiry, but the last status was approved
    assert all(e.data["state"] != "expired" for e in events)
    assert _pending_attr(hass) == "appr-1"


async def test_unexpected_error_does_not_leave_attribute_stuck(hass, freezer):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved")
    with patch(
        "custom_components.mcharbor.approvals.ApprovalTracker._on_approved",
        side_effect=RuntimeError("boom"),
    ):
        await _tick(hass, freezer)
    assert _pending_attr(hass) is None
    assert events[-1].data["state"] == "failed"
    assert entry.runtime_data.approvals.pending_for(SWITCH) is None


async def test_resume_matches_container_environment(hass):
    entry, client = await _setup(hass)
    path = "/api/containers/id-plex/restart"
    tracker = entry.runtime_data.approvals
    ok = tracker._locate(_approval("pending", path=path, environment_id="1"))
    assert ok[0] == "switch.plex_running"
    other = tracker._locate(_approval("pending", path=path, environment_id="99"))
    assert other == (None, None)


async def test_resume_ignores_approvals_ha_did_not_create(hass, freezer):
    """M5-H1: rows of the key's user that HA never requested are not tracked or notified."""
    entry, client = await _setup(hass)
    _own(entry, "appr-1")
    events = async_capture_events(hass, EVENT_APPROVAL)
    foreign = {"id": "appr-foreign", "path": "/api/stacks/prod-db/down"}
    client.get_my_approvals.side_effect = lambda status: [
        _approval(status, **foreign), _approval(status, id="appr-1"),
    ]
    await entry.runtime_data.approvals.resume()
    await hass.async_block_till_done()
    notes = async_get_persistent_notifications(hass)
    assert "mcharbor_approval_appr-foreign" not in notes
    assert NID in notes
    assert entry.runtime_data.approvals.tracked_count == 1
    assert [e.data["approval_id"] for e in events] == ["appr-1"]
    client.get_approval.return_value = _approval("approved", id="appr-foreign",
                                                 path="/api/stacks/prod-db/down")
    await _tick(hass, freezer)
    assert {c.args for c in client.get_approval.await_args_list} == {("appr-1",)}
    client.execute_approval.assert_not_awaited()


async def test_resume_with_nothing_stored_asks_nothing(hass):
    entry, client = await _setup(hass)
    client.get_my_approvals.reset_mock()
    client.get_my_approvals.side_effect = lambda status: [_approval(status)]
    await entry.runtime_data.approvals.resume()
    await hass.async_block_till_done()
    assert entry.runtime_data.approvals.tracked_count == 0
    assert NID not in async_get_persistent_notifications(hass)
    # Nothing stored: the server is not even asked.
    client.get_my_approvals.assert_not_called()


async def test_removing_the_entry_deletes_the_approval_store(hass, hass_storage):
    entry, client = await _setup(hass, hass_storage=hass_storage)
    await _hold_action(hass, client)
    assert _key(entry) in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _key(entry) not in hass_storage


async def test_track_persists_id_and_terminal_state_removes_it(hass, freezer, hass_storage):
    entry, client = await _setup(hass, hass_storage=hass_storage)
    await _hold_action(hass, client)
    assert _stored(hass_storage, entry) == ["appr-1"]
    client.get_approval.return_value = _approval("denied")
    await _tick(hass, freezer)
    assert _stored(hass_storage, entry) == []


async def test_stored_ids_survive_unload(hass, hass_storage):
    entry, client = await _setup(hass, hass_storage=hass_storage)
    await _hold_action(hass, client)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert _stored(hass_storage, entry) == ["appr-1"]


async def test_resume_prunes_stored_ids_the_server_no_longer_lists(hass, hass_storage):
    entry, client = await _setup(hass, owned=["appr-gone"], hass_storage=hass_storage)
    client.get_my_approvals.side_effect = None
    client.get_my_approvals.return_value = []
    await entry.runtime_data.approvals.resume()
    await hass.async_block_till_done()
    assert _stored(hass_storage, entry) == []


async def test_resume_does_not_prune_when_listing_failed(hass, hass_storage):
    def down(status):
        raise McHarborConnectionError("down")

    entry, client = await _setup(
        hass, owned=["appr-1"], hass_storage=hass_storage, listing=down
    )
    assert "appr-1" in entry.runtime_data.approvals._owned
    assert _stored(hass_storage, entry) == ["appr-1"]


async def test_resume_loads_stored_ids_from_storage(hass, hass_storage):
    entry, client = await _setup(
        hass,
        owned=["appr-1"],
        hass_storage=hass_storage,
        listing=lambda status: (
            [_approval("pending"), _approval("pending", id="appr-foreign")]
            if status == "pending" else []
        ),
    )
    notes = async_get_persistent_notifications(hass)
    assert NID in notes
    assert "mcharbor_approval_appr-foreign" not in notes
    assert entry.runtime_data.approvals.tracked_count == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/stacks/media/down"),
        ("POST", "/api/stacks/media/prune"),
        ("POST", "/api/containers/prune"),
        ("POST", "/api/containers/id-plex/exec"),
        ("POST", "/api/containers/id-plex/kill"),
        ("POST", "/api/containers/id-plex/up"),
        ("POST", "/api/stacks/media/recreate"),
        ("PUT", "/api/stacks/media"),
        ("PUT", "/api/containers/id-plex/files/content"),
        ("DELETE", "/api/containers/id-plex/files/content"),
        ("GET", "/api/stacks/media/stop"),
        ("POST", "/api/stacks/media/stop/extra"),
        ("POST", "/api/stacks/stop"),
        ("POST", "/api/other/media/stop"),
        ("POST", "/x/api/stacks/media/stop"),
    ],
)
async def test_approved_foreign_route_is_never_executed(hass, freezer, method, path):
    entry, client = await _setup(hass)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved", method=method, path=path)
    await _tick(hass, freezer)
    client.execute_approval.assert_not_awaited()
    assert MSG_APPROVED_MANUAL in async_get_persistent_notifications(hass)[NID]["message"]


@pytest.mark.parametrize(
    "path",
    [
        "/api/stacks/media/up",
        "/api/stacks/media/stop",
        "/api/stacks/media/restart",
        "/api/stacks/media/update?env=1",
        "/api/containers/id-plex/start?env=1",
        "/api/containers/id-plex/stop",
        "/api/containers/id-plex/restart",
        "/api/containers/id-plex/recreate",
    ],
)
async def test_approved_own_route_is_executed(hass, freezer, path):
    entry, client = await _setup(hass)
    await _hold_action(hass, client)
    client.get_approval.return_value = _approval("approved", path=path)
    await _tick(hass, freezer)
    client.execute_approval.assert_awaited_once_with("appr-1")


async def test_event_action_is_capped_label(hass):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_APPROVAL)
    entry.runtime_data.approvals.track(
        _hold(), label="Stop\nstack " + "B" * 300, entity_id=None,
        coordinator=entry.runtime_data.environments["1"],
    )
    await hass.async_block_till_done()
    action = events[-1].data["action"]
    assert "\n" not in action and len(action) <= 100
