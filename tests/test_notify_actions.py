"""Tests for the buttons of a phone notification (notify_actions.py).

A phone is a `mobile_app` config entry; the notify service name only says where to send.
Every tap goes through `services.async_run_verb`, so the identity, feature and admin checks
are the ones the actions have.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import timedelta

import pytest
from homeassistant.auth.const import GROUP_ID_READ_ONLY
from homeassistant.core import Context
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_mock_service,
)

from custom_components.mcharbor import notify_actions
from custom_components.mcharbor.api.errors import McHarborConnectionError
from custom_components.mcharbor.api.models import UpdateInfo
from custom_components.mcharbor.const import (
    CONF_APPROVAL_IDENTITY,
    CONF_APPROVER_TARGETS,
    CONF_FEATURES,
    CONF_NOTIFY_TARGETS,
    CONF_PHONE_MAP,
    CONF_UNLOCK_APPROVE,
    CONF_UNLOCK_INSTALL,
    EVENT_ACTION,
)
from tests._setup import (
    API_KEY,
    container,
    make_client,
    make_entry,
    patched,
    pre_enable,
    result,
    setup,
    stack,
)
from tests.test_services import PERMS as BASE_PERMS
from tests.test_services import alert, approval

ACTION_EVENT = "mobile_app_notification_action"
PIXEL = "notify.mobile_app_pixel"
TABLET = "notify.mobile_app_tablet"
SHA_A = "sha256:" + "a" * 64
SHA_B = "sha256:" + "b" * 64
SHA_C = "sha256:" + "c" * 64
PERMS = replace(BASE_PERMS, permissions=BASE_PERMS.permissions | {"updates.view"})
NOTIFY = {
    CONF_FEATURES: {
        "approve": True,
        "alert_ack": True,
        "notify_approvals": True,
        "notify_alerts": True,
        "notify_updates": True,
    },
    CONF_NOTIFY_TARGETS: [PIXEL],
    CONF_APPROVER_TARGETS: [PIXEL],
}


def _phone(hass, user, name="Pixel") -> MockConfigEntry:
    entry = MockConfigEntry(
        domain="mobile_app",
        entry_id=f"phone-{name.lower()}",
        data={"user_id": user.id, "device_name": name},
    )
    entry.add_to_hass(hass)
    return entry


class Env:
    """A running entry with one phone service mocked; `calls` are the notifications sent."""

    def __init__(self, hass, entry, client, calls):
        self.hass, self.entry, self.client, self.calls = hass, entry, client, calls

    async def request(self, *approvals):
        """The server now lists these as pending; one poll announces them."""
        self.client.get_approvals.return_value = list(approvals)
        await self.entry.runtime_data.approvals_feed.async_refresh()
        await self.hass.async_block_till_done()

    async def firing(self, *alerts):
        self.client.get_firing_alerts.return_value = list(alerts)
        await self.entry.runtime_data.alerts.async_refresh()
        await self.hass.async_block_till_done()

    async def tap(self, action, user, tag=None, extra=None):
        data = {"action": action, **({"tag": tag} if tag is not None else {}), **(extra or {})}
        context = Context(user_id=user.id) if user is not None else Context()
        self.hass.bus.async_fire(ACTION_EVENT, data, context=context)
        await self.hass.async_block_till_done()


async def _env(hass, user, perms=PERMS, options=None, phone=True) -> Env:
    if phone:
        _phone(hass, user)
    calls = async_mock_service(hass, "notify", "mobile_app_pixel")
    client = make_client(
        containers=[container("plex")], stacks=[replace(stack(), type="managed")]
    )
    client.get_firing_alerts.return_value = []
    client.check_stack_updates.return_value = {}
    client.check_container_updates.return_value = {"id-plex": UpdateInfo(False, SHA_A, SHA_A)}
    entry = make_entry(**{**NOTIFY, **(options or {})})
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "update", "1_container_plex_update", "plex_update")
    await setup(hass, entry, client, validation=result(perms=perms))
    await hass.async_block_till_done(wait_background_tasks=True)
    await entry.runtime_data.updates["1"].async_refresh()  # the first check is never announced
    await hass.async_block_till_done()
    return Env(hass, entry, client, calls)


def _data(call) -> dict:
    return call.data["data"]


def _buttons(call) -> dict[str, dict]:
    return {a["title"]: a for a in _data(call).get("actions", [])}


def _last_request(env) -> tuple[dict[str, dict], str]:
    """The buttons and the tag of the last notification sent."""
    call = env.calls[-1]
    return _buttons(call), _data(call)["tag"]


def _audit(hass):
    return async_capture_events(hass, EVENT_ACTION)


# ---- sending ---------------------------------------------------------------------------------


async def test_a_new_request_goes_to_the_approver_phone_with_both_buttons(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.request(approval())
    assert len(env.calls) == 1
    buttons, tag = _last_request(env)
    assert set(buttons) == {"Approve", "Deny"}
    assert tag
    assert _data(env.calls[0])["action_data"] == {"tag": tag}
    for button in buttons.values():
        assert button["action"].startswith("MCHARBOR_")


async def test_nothing_is_sent_to_a_phone_that_is_not_an_approver(hass, hass_admin_user):
    options = {CONF_NOTIFY_TARGETS: [PIXEL, TABLET], CONF_APPROVER_TARGETS: [TABLET]}
    env = await _env(hass, hass_admin_user, options=options)
    tablet = async_mock_service(hass, "notify", "mobile_app_tablet")
    _phone(hass, hass_admin_user, "Tablet")
    await env.request(approval())
    assert env.calls == []  # the pixel is no approver phone
    assert len(tablet) == 1  # only the tablet gets it


async def test_a_name_shared_by_two_phones_gets_no_buttons(hass, hass_admin_user, hass_owner_user):
    env = await _env(hass, hass_admin_user)
    MockConfigEntry(
        domain="mobile_app",
        entry_id="phone-other",
        data={"user_id": hass_owner_user.id, "device_name": "Pixel"},
    ).add_to_hass(hass)
    await env.request(approval())
    assert env.calls == []


async def test_no_notification_when_the_feature_is_off(hass, hass_admin_user):
    env = await _env(
        hass, hass_admin_user, options={CONF_FEATURES: {"approve": True}}
    )
    await env.request(approval())
    assert env.calls == []


@pytest.mark.parametrize(
    ("options", "approve", "install", "ack"),
    [
        ({}, True, True, True),
        ({CONF_UNLOCK_APPROVE: False}, False, True, True),
        ({CONF_UNLOCK_INSTALL: False}, True, False, True),
        ({CONF_UNLOCK_APPROVE: False, CONF_UNLOCK_INSTALL: False}, False, False, True),
    ],
)
async def test_unlock_flags_follow_options(hass, hass_admin_user, options, approve, install, ack):
    env = await _env(hass, hass_admin_user, options=options)
    await env.request(approval())
    assert _buttons(env.calls[-1])["Approve"]["authenticationRequired"] is approve
    await env.firing(alert())
    assert _buttons(env.calls[-1])["Acknowledge"]["authenticationRequired"] is ack
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(True, SHA_A, SHA_B)}
    await env.entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()
    assert _buttons(env.calls[-1])["Install"]["authenticationRequired"] is install


async def test_approve_button_absent_without_service_kind(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user, perms=replace(PERMS, kind="user"))
    await env.request(approval())
    assert set(_buttons(env.calls[-1])) == {"Deny"}


async def test_deny_needs_decide_permission(hass, hass_admin_user):
    perms = replace(PERMS, permissions=PERMS.permissions - {"approvals.decide"})
    env = await _env(hass, hass_admin_user, perms=perms)
    await env.request(approval())
    assert set(_buttons(env.calls[-1])) == set()  # still told, nothing to press


async def test_approve_hidden_on_requester_phone_in_phone_map_mode(hass, hass_admin_user):
    options = {CONF_APPROVAL_IDENTITY: "phone_map", CONF_PHONE_MAP: {"phone-pixel": "alice"}}
    env = await _env(hass, hass_admin_user, options=options)
    await env.request(approval(requester="alice"))
    assert set(_buttons(env.calls[-1])) == {"Deny"}
    await env.request(approval(requester="alice"), approval("ap2", requester="carol"))
    assert set(_buttons(env.calls[-1])) == {"Approve", "Deny"}


async def test_an_unmapped_phone_gets_no_buttons_in_phone_map_mode(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user, options={CONF_APPROVAL_IDENTITY: "phone_map"})
    await env.request(approval())
    assert _buttons(env.calls[-1]) == {}


async def test_an_alert_without_a_subject_gets_no_ack_button(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.firing(alert(subject_id=None))
    assert len(env.calls) == 1
    assert _buttons(env.calls[0]) == {}


async def test_ack_button_absent_when_the_key_cannot_acknowledge(hass, hass_admin_user):
    perms = replace(PERMS, permissions=PERMS.permissions - {"alerts.acknowledge"})
    env = await _env(hass, hass_admin_user, perms=perms)
    await env.firing(alert())
    assert _buttons(env.calls[0]) == {}


async def test_a_resolved_alert_clears_its_notification(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.firing(alert())
    tag = _data(env.calls[-1])["tag"]
    await env.firing()
    assert env.calls[-1].data["message"] == "clear_notification"
    assert _data(env.calls[-1])["tag"] == tag


# ---- tapping: the cases that must do nothing -------------------------------------------------


async def _approve_token(env):
    await env.request(approval())
    buttons, tag = _last_request(env)
    return buttons["Approve"]["action"], buttons["Deny"]["action"], tag


async def test_valid_approve_decides_once_and_audits_once(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    events = _audit(hass)
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_awaited_once()
    assert env.client.decide_approval.await_args.args[:2] == ("ap1", True)
    assert [(e.data["action"], e.data["source"], e.data["result"]) for e in events] == [
        ("approve", "notification", "done")
    ]
    assert events[0].data["device"] == PIXEL


async def test_deny_decides_once(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    _approve, deny, tag = await _approve_token(env)
    await env.tap(deny, hass_admin_user, tag)
    assert env.client.decide_approval.await_args.args[:2] == ("ap1", False)


async def test_forged_unknown_token_noop(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    sent = len(env.calls)
    events = _audit(hass)
    # The real tag and the bound user: only the unknown token can be what refuses these.
    for action in ("MCHARBOR_APPROVE_forged", "MCHARBOR_APPROVE_", "MCHARBOR_", "MCHARBOR_X_y_z"):
        await env.tap(action, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert len(env.calls) == sent  # silent: no notification is changed
    assert events == []  # an unknown token logs at debug level only: no audit event
    # The forged taps spent nothing: the real button still works, once.
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_awaited_once()


async def test_other_events_are_ignored(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    events = _audit(hass)
    await env.tap("URI", hass_admin_user)
    await env.tap("confirm", hass_admin_user)
    hass.bus.async_fire(ACTION_EVENT, {"action": 5})
    hass.bus.async_fire(ACTION_EVENT, {})
    await hass.async_block_till_done()
    assert events == []


async def test_double_tap_runs_once(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    events = _audit(hass)
    await env.tap(approve, hass_admin_user, tag)
    await env.tap(approve, hass_admin_user, tag)
    assert env.client.decide_approval.await_count == 1
    assert [e.data["result"] for e in events] == ["done"]  # the second tap is an unknown token


async def test_two_taps_at_the_same_moment_run_once(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    context = Context(user_id=hass_admin_user.id)
    for _ in range(2):
        hass.bus.async_fire(ACTION_EVENT, {"action": approve, "tag": tag}, context=context)
    await hass.async_block_till_done()
    assert env.client.decide_approval.await_count == 1


async def test_tap_after_restart_ignored(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    with patched(env.client, validation=result(perms=PERMS)):
        assert await hass.config_entries.async_reload(env.entry.entry_id)
        await hass.async_block_till_done()
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()


async def test_wrong_tag_noop(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    events = _audit(hass)
    await env.tap(approve, hass_admin_user, "another-tag")
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]
    # The token is spent by the wrong tap: the right tag cannot use it afterwards.
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()


async def test_a_missing_tag_is_a_wrong_tag(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, _tag = await _approve_token(env)
    await env.tap(approve, hass_admin_user, None)
    env.client.decide_approval.assert_not_awaited()


async def test_the_tag_may_come_in_action_data_as_on_ios(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    await env.tap(approve, hass_admin_user, None, extra={"action_data": {"tag": tag}})
    env.client.decide_approval.assert_awaited_once()


async def test_expired_noop(hass, hass_admin_user, freezer):
    env = await _env(hass, hass_admin_user)
    soon = dt_util.utcnow() + timedelta(minutes=10)
    await env.request(replace(approval(), expires_at=soon))
    buttons, tag = _last_request(env)
    freezer.move_to(soon + timedelta(seconds=1))
    events = _audit(hass)
    await env.tap(buttons["Approve"]["action"], hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    # A known token that ran out keeps its audit event, with the entry it belongs to.
    assert [e.data["result"] for e in events] == ["denied"]
    assert events[0].data["entry_id"] == env.entry.entry_id


async def _demote(hass, user):
    """The user stops being an administrator after the buttons were sent."""
    await hass.auth.async_update_user(user, group_ids=[GROUP_ID_READ_ONLY])


async def test_non_admin_noop(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    await _demote(hass, hass_admin_user)
    events = _audit(hass)
    sent = len(env.calls)
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]
    assert len(env.calls) == sent


async def test_not_approver_phone_noop(hass, hass_admin_user, hass_owner_user):
    """An admin whose phone is not the approver phone cannot use the approver's button."""
    env = await _env(hass, hass_admin_user)
    _phone(hass, hass_owner_user, "Tablet")  # not an approver target
    approve, _deny, tag = await _approve_token(env)
    events = _audit(hass)
    await env.tap(approve, hass_owner_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]
    # The spent token is not given back to the right user.
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()


async def test_no_user_on_the_event_noop(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    await env.tap(approve, None, tag)
    env.client.decide_approval.assert_not_awaited()


async def test_a_verb_other_than_the_token_was_minted_for_noop(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    token = approve.removeprefix("MCHARBOR_APPROVE_")
    await env.tap(f"MCHARBOR_DENY_{token}", hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()


async def test_not_pending_does_not_decide(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    # Someone decided it in McHarbor meanwhile; the poll has not seen that yet.
    env.client.get_approvals.return_value = []
    env.client.get_approval.return_value = replace(approval(), status="denied")
    events = _audit(hass)
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["expired"]


async def test_a_resolved_alert_is_not_acknowledged(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.firing(alert())
    buttons, tag = _last_request(env)
    env.client.get_firing_alerts.return_value = []
    await env.tap(buttons["Acknowledge"]["action"], hass_admin_user, tag)
    env.client.acknowledge_alert.assert_not_awaited()


async def test_ack_runs_the_action_with_the_cached_ids(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.firing(alert())
    buttons, tag = _last_request(env)
    events = _audit(hass)
    await env.tap(buttons["Acknowledge"]["action"], hass_admin_user, tag)
    env.client.acknowledge_alert.assert_awaited_once_with("rule-1", "1", "c1")
    assert [(e.data["action"], e.data["result"]) for e in events] == [
        ("acknowledge_alert", "done")
    ]


async def test_install_updates_the_container(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(True, SHA_A, SHA_B)}
    await env.entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()
    buttons, tag = _last_request(env)
    assert set(buttons) == {"Install"}
    events = _audit(hass)
    await env.tap(buttons["Install"]["action"], hass_admin_user, tag)
    env.client.recreate_container.assert_awaited_once_with("1", "id-plex")
    assert [(e.data["action"], e.data["result"]) for e in events] == [("install", "done")]


async def test_an_update_seen_before_is_not_announced_twice(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(True, SHA_A, SHA_B)}
    for _ in range(3):
        await env.entry.runtime_data.updates["1"].async_refresh()
        await hass.async_block_till_done()
    assert len(env.calls) == 1
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(True, SHA_A, SHA_C)}
    await env.entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()
    assert len(env.calls) == 2


async def test_install_of_an_update_that_is_gone_does_nothing(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(True, SHA_A, SHA_B)}
    await env.entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()
    buttons, tag = _last_request(env)
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(False, SHA_B, SHA_B)}
    await env.entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()
    await env.tap(buttons["Install"]["action"], hass_admin_user, tag)
    env.client.recreate_container.assert_not_awaited()


async def test_install_by_a_non_admin_noop(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(True, SHA_A, SHA_B)}
    await env.entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()
    buttons, tag = _last_request(env)
    await _demote(hass, hass_admin_user)
    await env.tap(buttons["Install"]["action"], hass_admin_user, tag)
    env.client.recreate_container.assert_not_awaited()


# ---- identity --------------------------------------------------------------------------------


async def test_the_phone_is_named_by_its_notify_target_in_the_note(hass, hass_admin_user):
    options = {CONF_APPROVAL_IDENTITY: "phone_map", CONF_PHONE_MAP: {"phone-pixel": "bob"}}
    env = await _env(hass, hass_admin_user, options=options)
    approve, _deny, tag = await _approve_token(env)
    await env.tap(approve, hass_admin_user, tag)
    note = env.client.decide_approval.await_args.args[2]
    assert note == f"Home Assistant: bob ({hass_admin_user.name} via {PIXEL})"


async def test_phone_map_refuses_the_requester_on_the_tap_too(hass, hass_admin_user):
    options = {CONF_APPROVAL_IDENTITY: "phone_map", CONF_PHONE_MAP: {"phone-pixel": "alice"}}
    env = await _env(hass, hass_admin_user, options=options)
    await env.request(approval(requester="carol"))
    buttons, tag = _last_request(env)
    # The requester changes after the button was sent; the verb path still refuses.
    env.client.get_approvals.return_value = [approval(requester="alice")]
    events = _audit(hass)
    await env.tap(buttons["Approve"]["action"], hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]


async def test_a_renamed_phone_does_not_change_who_may_tap(
    hass, hass_admin_user, hass_owner_user
):
    env = await _env(hass, hass_admin_user)
    pixel = hass.config_entries.async_get_entry("phone-pixel")
    approve, _deny, tag = await _approve_token(env)
    # The admin's phone is renamed, and the owner's phone takes the name "Pixel".
    hass.config_entries.async_update_entry(
        pixel, data={**pixel.data, "device_name": "Renamed"}
    )
    _phone(hass, hass_owner_user, "Pixel")
    await env.tap(approve, hass_owner_user, tag)
    env.client.decide_approval.assert_not_awaited()
    # A new request now goes to the phone that carries the name, not to the old owner.
    await env.request(approval("ap2"))
    buttons, new_tag = _last_request(env)
    await env.tap(buttons["Approve"]["action"], hass_admin_user, new_tag)
    env.client.decide_approval.assert_not_awaited()
    await env.request(approval("ap2"), approval("ap3"))
    buttons, new_tag = _last_request(env)
    await env.tap(buttons["Approve"]["action"], hass_owner_user, new_tag)
    env.client.decide_approval.assert_awaited_once()
    assert env.client.decide_approval.await_args.args[:2] == ("ap3", True)


# ---- what is never shown ---------------------------------------------------------------------


async def test_logs_never_contain_token(hass, hass_admin_user, caplog):
    caplog.set_level(logging.DEBUG)
    env = await _env(hass, hass_admin_user)
    approve, deny, tag = await _approve_token(env)
    tokens = [approve.removeprefix("MCHARBOR_APPROVE_"), deny.removeprefix("MCHARBOR_DENY_")]
    events = _audit(hass)
    await env.tap(approve, hass_admin_user, tag)  # used
    await env.tap(approve, hass_admin_user, tag)  # reused
    await env.tap(deny, hass_admin_user, "wrong")  # wrong tag
    await env.tap("MCHARBOR_APPROVE_forged-token-1234567", hass_admin_user, tag)
    for text in (caplog.text, json.dumps([dict(e.data) for e in events], default=str)):
        for token in tokens + ["forged-token-1234567"]:
            assert token not in text
        assert "MCHARBOR_" not in text
        assert API_KEY not in text


async def test_the_notification_holds_no_key_and_no_token_outside_the_buttons(
    hass, hass_admin_user
):
    env = await _env(hass, hass_admin_user)
    approve, deny, _tag = await _approve_token(env)
    call = env.calls[-1]
    text = json.dumps(call.data, default=str)
    assert API_KEY not in text
    for token in (approve.removeprefix("MCHARBOR_APPROVE_"), deny.removeprefix("MCHARBOR_DENY_")):
        assert text.count(token) == 1  # only inside its own action id


async def test_outcome_replaces_notification_same_tag(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    await env.tap(approve, hass_admin_user, tag)
    outcome = env.calls[-1]
    assert len(env.calls) == 2
    assert _data(outcome)["tag"] == tag
    assert "actions" not in _data(outcome) or _data(outcome)["actions"] == []
    assert "Approved" in outcome.data["message"]
    assert "media" in outcome.data["message"]


async def test_a_refused_decision_also_replaces_the_buttons(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    env.client.decide_approval.side_effect = McHarborConnectionError()
    await env.tap(approve, hass_admin_user, tag)
    outcome = env.calls[-1]
    assert _data(outcome)["tag"] == tag
    assert "actions" not in _data(outcome) or _data(outcome)["actions"] == []
    assert "Could not" in outcome.data["message"]


# ---- the phone is bound by its entry, not only by its name -----------------------------------


async def _two_phones(hass, user):
    """The env with its pixel, plus a tablet of the same user; the tablet service is mocked."""
    env = await _env(hass, user)
    tablet_calls = async_mock_service(hass, "notify", "mobile_app_tablet")
    _phone(hass, user, "Tablet")
    return env, tablet_calls


def _rename(hass, entry_id, name):
    entry = hass.config_entries.async_get_entry(entry_id)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "device_name": name})


async def test_names_swapped_between_two_phones_of_one_user_is_refused(hass, hass_admin_user):
    env, tablet_calls = await _two_phones(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    _rename(hass, "phone-pixel", "Tablet")
    _rename(hass, "phone-tablet", "Pixel")
    events = _audit(hass)
    sent = len(env.calls)
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]
    assert len(env.calls) == sent  # nobody who now owns the name is told anything
    assert tablet_calls == []


async def test_a_phone_moved_to_another_user_is_refused(hass, hass_admin_user, hass_owner_user):
    env = await _env(hass, hass_admin_user)
    approve, deny, tag = await _approve_token(env)
    pixel = hass.config_entries.async_get_entry("phone-pixel")
    hass.config_entries.async_update_entry(
        pixel, data={**pixel.data, "user_id": hass_owner_user.id}
    )
    events = _audit(hass)
    sent = len(env.calls)
    await env.tap(approve, hass_admin_user, tag)  # the user the button was sent to
    await env.tap(deny, hass_owner_user, tag)  # the user the phone belongs to now
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied", "denied"]
    assert len(env.calls) == sent


async def test_a_phone_that_is_no_longer_there_is_refused(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    pixel = hass.config_entries.async_get_entry("phone-pixel")
    # No device name: the entry is no phone any more (removing it loads the whole integration).
    hass.config_entries.async_update_entry(pixel, data={"user_id": hass_admin_user.id})
    events = _audit(hass)
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]


async def test_a_name_taken_by_a_second_phone_after_the_send_is_refused(
    hass, hass_admin_user, hass_owner_user
):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    MockConfigEntry(  # a second phone with the same name appears
        domain="mobile_app",
        entry_id="phone-other",
        data={"user_id": hass_owner_user.id, "device_name": "Pixel"},
    ).add_to_hass(hass)
    sent = len(env.calls)
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert len(env.calls) == sent


async def test_the_binding_holds_the_phone_entry_id(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, _tag = await _approve_token(env)
    token = approve.removeprefix("MCHARBOR_APPROVE_")
    binding = env.entry.runtime_data.notify.tokens.consume(token, dt_util.utcnow())
    assert binding.phone_entry_id == "phone-pixel"
    assert binding.device == PIXEL


# ---- who gets buttons ------------------------------------------------------------------------


async def test_a_phone_of_a_non_admin_is_told_but_gets_no_buttons(hass, hass_read_only_user):
    env = await _env(hass, hass_read_only_user)
    await env.firing(alert())
    assert len(env.calls) == 1  # alerts go to the notify targets, whoever owns the phone
    assert _buttons(env.calls[0]) == {}
    await env.request(approval())
    assert len(env.calls) == 2
    assert _buttons(env.calls[1]) == {}
    assert len(env.entry.runtime_data.notify.tokens) == 0  # nothing was minted


async def test_a_phone_of_an_inactive_admin_gets_no_buttons(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await hass.auth.async_update_user(hass_admin_user, is_active=False)
    await env.firing(alert())
    assert len(env.calls) == 1
    assert _buttons(env.calls[0]) == {}
    assert len(env.entry.runtime_data.notify.tokens) == 0


# ---- the token store is bounded --------------------------------------------------------------


async def test_a_token_never_outlives_a_day(hass, hass_admin_user, freezer):
    env = await _env(hass, hass_admin_user)
    far = dt_util.utcnow() + timedelta(days=10)
    await env.request(replace(approval(), expires_at=far))
    buttons, tag = _last_request(env)
    freezer.move_to(dt_util.utcnow() + timedelta(hours=25))
    events = _audit(hass)
    await env.tap(buttons["Approve"]["action"], hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]


async def test_the_oldest_tokens_go_first_at_the_cap(hass, hass_admin_user, monkeypatch):
    monkeypatch.setattr(notify_actions, "MAX_OPEN_TOKENS", 4)
    env = await _env(hass, hass_admin_user)
    await env.request(approval("ap1"))
    first, first_tag = _last_request(env)
    await env.request(approval("ap1"), approval("ap2"))
    await env.request(approval("ap1"), approval("ap2"), approval("ap3"))
    last, last_tag = _last_request(env)
    assert len(env.entry.runtime_data.notify.tokens) == 4
    await env.tap(first["Approve"]["action"], hass_admin_user, first_tag)
    env.client.decide_approval.assert_not_awaited()  # evicted
    await env.tap(last["Approve"]["action"], hass_admin_user, last_tag)
    env.client.decide_approval.assert_awaited_once()


async def test_the_cap_is_a_constant():
    from custom_components.mcharbor.const import MAX_OPEN_TOKENS

    assert MAX_OPEN_TOKENS == 200


async def test_tokens_end_when_the_request_is_decided_elsewhere(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    assert len(env.entry.runtime_data.notify.tokens) == 2
    env.client.get_approvals.return_value = []
    env.client.get_approval.return_value = replace(approval(), status="denied")
    await env.entry.runtime_data.approvals_feed.async_refresh()
    await hass.async_block_till_done()
    assert len(env.entry.runtime_data.notify.tokens) == 0
    events = _audit(hass)
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()
    assert events == []  # an unknown token now: debug log only


async def test_tokens_end_when_the_feed_gives_up_on_a_request(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, _deny, tag = await _approve_token(env)
    assert len(env.entry.runtime_data.notify.tokens) == 2
    env.client.get_approvals.return_value = []
    env.client.get_approval.side_effect = McHarborConnectionError("down")
    feed = env.entry.runtime_data.approvals_feed
    sent = len(env.calls)
    for _ in range(4):
        await feed.async_refresh()
    assert len(env.entry.runtime_data.notify.tokens) == 2  # still being retried
    await feed.async_refresh()  # the fifth failed lookup: given up
    await hass.async_block_till_done()
    assert len(env.entry.runtime_data.notify.tokens) == 0
    assert len(env.calls) == sent  # no outcome word fits: nothing is sent
    env.client.get_approval.side_effect = None
    await env.tap(approve, hass_admin_user, tag)
    env.client.decide_approval.assert_not_awaited()


async def test_tokens_end_when_the_alert_resolves(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.firing(alert("a1"), alert("a2"))
    assert len(env.entry.runtime_data.notify.tokens) == 2
    await env.firing(alert("a2"))  # a1 resolved: only its token goes
    assert len(env.entry.runtime_data.notify.tokens) == 1


# ---- what the requester controls is shown as text --------------------------------------------


async def test_requester_text_cannot_carry_markup(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    hostile = replace(
        approval(), resource_name="<b>media</b> & co", path="/x<script>alert(1)</script>"
    )
    await env.request(hostile)
    call = env.calls[-1]
    text = call.data["message"] + call.data.get("title", "")
    assert "<" not in text and ">" not in text
    assert "&lt;b&gt;media&lt;/b&gt; &amp; co" in text
    await env.firing(
        replace(alert(), alert_name="<i>CPU</i>", subject_name="<a href=x>plex</a>", message="a&b<")
    )
    call = env.calls[-1]
    text = call.data["message"] + call.data.get("title", "")
    assert "<" not in text and ">" not in text
    assert "a&amp;b&lt;" in text


async def test_the_outcome_text_cannot_carry_markup_either(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.request(replace(approval(), resource_name="<b>media</b>"))
    buttons, tag = _last_request(env)
    await env.tap(buttons["Approve"]["action"], hass_admin_user, tag)
    message = env.calls[-1].data["message"]
    assert "<" not in message and ">" not in message
    assert "&lt;b&gt;media&lt;/b&gt;" in message


async def test_every_notification_is_private_on_the_lock_screen(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.request(approval())
    assert _data(env.calls[-1])["visibility"] == "private"
    await env.firing(alert())
    assert _data(env.calls[-1])["visibility"] == "private"
    env.client.check_container_updates.return_value = {"id-plex": UpdateInfo(True, SHA_A, SHA_B)}
    await env.entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()
    assert _data(env.calls[-1])["visibility"] == "private"
    buttons, tag = _last_request(env)
    await env.tap(buttons["Install"]["action"], hass_admin_user, tag)
    assert _data(env.calls[-1])["visibility"] == "private"  # the outcome too


# ---- audit and log details -------------------------------------------------------------------


async def test_an_early_refusal_names_the_entity_like_a_run_does(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    approve, deny, tag = await _approve_token(env)
    events = _audit(hass)
    await env.tap(deny, hass_admin_user, "wrong-tag")  # refused early
    await env.tap(approve, hass_admin_user, tag)  # runs
    refused, ran = events
    assert refused.data["result"] == "denied"
    assert ran.data["target"].startswith("event.")
    assert refused.data["target"] == ran.data["target"]
    assert refused.data["target"] != "ap1"


async def test_an_early_refusal_of_an_acknowledge_names_the_entity(hass, hass_admin_user):
    env = await _env(hass, hass_admin_user)
    await env.firing(alert("a1"))
    first, tag1 = _last_request(env)
    await env.firing(alert("a1"), alert("a2"))
    second, tag2 = _last_request(env)
    events = _audit(hass)
    await env.tap(first["Acknowledge"]["action"], hass_admin_user, "wrong-tag")
    await env.tap(second["Acknowledge"]["action"], hass_admin_user, tag2)
    refused, ran = events
    assert ran.data["target"].startswith("event.")
    assert refused.data["target"] == ran.data["target"]


async def test_a_shared_notify_name_logs_one_warning_per_send(
    hass, hass_admin_user, hass_owner_user, caplog
):
    env = await _env(hass, hass_admin_user)
    MockConfigEntry(
        domain="mobile_app",
        entry_id="phone-other",
        data={"user_id": hass_owner_user.id, "device_name": "Pixel"},
    ).add_to_hass(hass)
    caplog.clear()
    await env.request(approval())
    warnings = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and r.name == notify_actions.__name__
    ]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert PIXEL in text
    assert "MCHARBOR_" not in text
    assert hass_admin_user.name not in text and hass_owner_user.name not in text
    assert "phone-" not in text


