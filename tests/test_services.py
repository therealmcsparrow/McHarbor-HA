"""Tests for the five actions (services.py) and the `mcharbor_action` audit event."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import voluptuous as vol
import yaml
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborConnectionError,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import AlertEvent, Approval, ApprovalHold, Permissions
from custom_components.mcharbor.const import (
    CONF_APPROVAL_IDENTITY,
    CONF_FEATURES,
    CONF_PHONE_MAP,
    DOMAIN,
    EVENT_ACTION,
)
from custom_components.mcharbor.services import async_run_verb
from tests._setup import (
    API_KEY,
    container,
    make_client,
    make_entry,
    pre_enable,
    result,
    setup,
    stack,
)

BASE = Path(__file__).parents[1] / "custom_components" / "mcharbor"

PERMS = Permissions(
    permissions=frozenset(
        {
            "environments.view",
            "containers.view",
            "stacks.view",
            "events.view",
            "containers.manage",
            "stacks.manage",
            "alerts.view",
            "alerts.acknowledge",
            "approvals.view",
            "approvals.decide",
        }
    ),
    wildcard=False,
    kind="service",
    features=frozenset({"approvals.on_behalf"}),
)
FEATURES_ON = {CONF_FEATURES: {"alert_ack": True, "approve": True}}
HOLD = ApprovalHold(
    approval_id="appr-1",
    category="stack",
    required_approvers=1,
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
)

CONTAINER = "sensor.plex_state"
STACK = "switch.media_running"
ALERTS = "event.local_alerts"
APPROVALS = "event.mcharbor_approvals"
PIXEL = "notify.mobile_app_pixel"
# The map holds the id of the phone's mobile_app config entry, never its notify name.
PHONE_MAP = {CONF_PHONE_MAP: {"phone-pixel": "bob"}}


def alert(aid="a1", subject_id="c1", env_id="1") -> AlertEvent:
    return AlertEvent(
        id=aid,
        alert_id="rule-1",
        alert_name="High CPU",
        environment_id=env_id,
        subject_name="plex",
        state="firing",
        severity="critical",
        message="CPU 99%",
        created_at="2026-12-05T10:00:00Z",
        subject_id=subject_id,
    )


def approval(aid="ap1", requester="alice", method="POST", requester_id="u-req") -> Approval:
    return Approval(
        id=aid,
        status="pending",
        category="stack",
        environment_id="1",
        method=method,
        path="/stacks/media/stop",
        resource_name="media",
        expires_at=None,
        result_status=None,
        result_code="",
        requester_id=requester_id,
        requester_name=requester,
    )


async def _setup(hass, perms=PERMS, options=None, alerts=(), approvals=()):
    client = make_client(containers=[container("plex")], stacks=[stack()])
    client.get_firing_alerts.return_value = list(alerts)
    client.get_approvals.return_value = list(approvals)
    entry = make_entry(**(FEATURES_ON if options is None else options))
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client, validation=result(perms=perms))
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry, client


def _phone(hass, user, name="Pixel", entry_id=None) -> str:
    """A phone of `user`; returns the id of its mobile_app entry (default `phone-<name>`)."""
    entry_id = entry_id or f"phone-{name.lower()}"
    MockConfigEntry(
        domain="mobile_app",
        entry_id=entry_id,
        data={"user_id": user.id, "device_name": name},
    ).add_to_hass(hass)
    return entry_id


async def _call(hass, service, user=None, **data):
    context = Context(user_id=user.id) if user is not None else Context()
    await hass.services.async_call(DOMAIN, service, data, blocking=True, context=context)


def _key(err: HomeAssistantError) -> str | None:
    return err.translation_key


# ---- registration, schema, targets -----------------------------------------------------------


async def test_actions_are_registered_without_an_entry(hass):
    from custom_components.mcharbor import async_setup

    assert await async_setup(hass, {})
    for name in ("container_action", "stack_action", "acknowledge_alert", "approve", "deny"):
        assert hass.services.has_service(DOMAIN, name)


@pytest.mark.parametrize(
    "data",
    [
        {"device_id": "abc123", "action": "stop"},
        {"area_id": "kitchen", "action": "stop"},
        {"entity_id": "plex", "action": "stop"},
        {"entity_id": "all", "action": "stop"},
        {"entity_id": [CONTAINER, STACK], "action": "stop"},
        {"entity_id": CONTAINER, "action": "delete"},
        {"entity_id": CONTAINER, "action": "stop", "container_id": "id-plex"},
        {"entity_id": CONTAINER},
    ],
)
async def test_rejects_non_entity_target(hass, data):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(vol.Invalid):
        await _call(hass, "container_action", **data)
    client.container_action.assert_not_awaited()
    assert events == []


@pytest.mark.parametrize(
    "target", ["light.kitchen", "sensor.does_not_exist", "event.local_alerts"]
)
async def test_rejects_foreign_entity(hass, target):
    entry, client = await _setup(hass)
    er.async_get(hass).async_get_or_create("light", "hue", "k1", suggested_object_id="kitchen")
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "container_action", entity_id=target, action="stop")
    assert _key(err.value) in ("target_not_mcharbor", "target_wrong_kind")
    assert err.value.translation_domain == DOMAIN
    client.container_action.assert_not_awaited()
    assert len(events) == 1
    assert events[0].data["result"] == "failed"


async def test_entity_of_another_integration_with_a_loaded_entry_is_refused(hass):
    """Only the platform check stands between a foreign entity and McHarbor's data."""
    entry, client = await _setup(hass)
    other = MockConfigEntry(domain="foreign", state=ConfigEntryState.LOADED)
    other.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor", "foreign", "k2", config_entry=other, suggested_object_id="plex_state_foreign"
    )
    try:
        with pytest.raises(ServiceValidationError) as err:
            await _call(
                hass, "container_action", entity_id="sensor.plex_state_foreign", action="stop"
            )
        assert _key(err.value) == "target_not_mcharbor"
        client.container_action.assert_not_awaited()
    finally:
        other.mock_state(hass, ConfigEntryState.NOT_LOADED)  # nothing to unload at teardown


async def test_wrong_kind_of_entity_for_each_action(hass):
    entry, client = await _setup(hass, alerts=[alert()], approvals=[approval()])
    cases = [
        ("container_action", STACK, {"action": "stop"}),
        ("stack_action", CONTAINER, {"action": "stop"}),
        ("acknowledge_alert", APPROVALS, {"alert": "a1"}),
        ("approve", ALERTS, {"approval": "ap1"}),
        ("deny", CONTAINER, {"approval": "ap1"}),
    ]
    for service, target, data in cases:
        with pytest.raises(ServiceValidationError) as err:
            await _call(hass, service, entity_id=target, **data)
        assert _key(err.value) == "target_wrong_kind", service
    client.container_action.assert_not_awaited()
    client.stack_action.assert_not_awaited()
    client.acknowledge_alert.assert_not_awaited()
    client.decide_approval.assert_not_awaited()


# ---- authorization ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "target", "data"),
    [
        ("acknowledge_alert", ALERTS, {"alert": "a1"}),
        ("approve", APPROVALS, {"approval": "ap1"}),
        ("deny", APPROVALS, {"approval": "ap1"}),
    ],
)
async def test_non_admin_unauthorized_for_ack_approve_deny(
    hass, hass_read_only_user, service, target, data
):
    entry, client = await _setup(hass, alerts=[alert()], approvals=[approval()])
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(Unauthorized):
        await _call(hass, service, hass_read_only_user, entity_id=target, **data)
    client.acknowledge_alert.assert_not_awaited()
    client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]
    assert events[0].data["user_id"] == hass_read_only_user.id


async def test_admin_and_automation_may_ack(hass, hass_admin_user):
    entry, client = await _setup(hass, alerts=[alert()])
    await _call(hass, "acknowledge_alert", hass_admin_user, entity_id=ALERTS, alert="a1")
    await _call(hass, "acknowledge_alert", None, entity_id=ALERTS, alert="a1")
    assert client.acknowledge_alert.await_count == 2


async def test_container_action_any_user(hass, hass_read_only_user):
    entry, client = await _setup(hass)
    await _call(hass, "container_action", hass_read_only_user, entity_id=CONTAINER, action="stop")
    client.container_action.assert_awaited_once_with("1", "id-plex", "stop")
    await _call(hass, "stack_action", hass_read_only_user, entity_id=STACK, action="restart")
    client.stack_action.assert_awaited_once_with("1", "media", "restart")


async def test_stack_of_the_same_name_in_two_environments_acts_in_the_entitys_own(hass):
    entry, client = await _setup(hass)
    twin = SimpleNamespace(
        env_id="0",
        hass=hass,
        data=SimpleNamespace(stacks={"media": stack()}),
        async_request_refresh=AsyncMock(),
        async_request_stacks_refresh=AsyncMock(),
        async_shutdown=AsyncMock(),
    )
    # Another environment, listed first, has a stack of the same name.
    entry.runtime_data.environments = {"0": twin, **entry.runtime_data.environments}
    await _call(hass, "stack_action", entity_id=STACK, action="restart")
    client.stack_action.assert_awaited_once_with("1", "media", "restart")
    twin.async_request_refresh.assert_not_awaited()


# ---- features --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "target", "data"),
    [
        ("acknowledge_alert", ALERTS, {"alert": "a1"}),
        ("approve", APPROVALS, {"approval": "ap1"}),
    ],
)
async def test_refuses_when_feature_is_off(hass, hass_admin_user, service, target, data):
    # alert_ack and approve are off by default.
    entry, client = await _setup(hass, options={}, alerts=[alert()], approvals=[approval()])
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, service, hass_admin_user, entity_id=target, **data)
    assert _key(err.value) == "feature_unavailable"
    assert err.value.translation_domain == DOMAIN
    client.acknowledge_alert.assert_not_awaited()
    client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]


@pytest.mark.parametrize(
    ("service", "target", "missing"),
    [
        ("container_action", CONTAINER, "containers.manage"),
        # The stack switch is not created for a read-only key; its status sensor is.
        ("stack_action", "sensor.media_status", "stacks.manage"),
    ],
)
async def test_refuses_when_the_key_cannot_act(hass, hass_admin_user, service, target, missing):
    read_only = replace(PERMS, permissions=PERMS.permissions - {missing})
    entry, client = await _setup(hass, perms=read_only)
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, service, hass_admin_user, entity_id=target, action="stop")
    assert _key(err.value) == "feature_unavailable"
    client.container_action.assert_not_awaited()
    client.stack_action.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"]


async def test_container_action_off_by_user(hass):
    entry, client = await _setup(hass, options={CONF_FEATURES: {"container_control": False}})
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "container_action", entity_id=CONTAINER, action="stop")
    assert _key(err.value) == "feature_unavailable"
    client.container_action.assert_not_awaited()


async def test_approve_refused_for_a_person_key(hass, hass_admin_user):
    person = replace(PERMS, kind="user")
    entry, client = await _setup(hass, perms=person, approvals=[approval()])
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "feature_unavailable"
    client.decide_approval.assert_not_awaited()


async def test_deny_needs_approvals_on_and_decide_not_approve(hass, hass_admin_user):
    # `approve` stays off: deny follows `approvals` plus approvals.decide.
    entry, client = await _setup(hass, options={}, approvals=[approval()])
    await _call(hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert client.decide_approval.await_args.args[:2] == ("ap1", False)


async def test_deny_refused_without_approvals_decide(hass, hass_admin_user):
    only_view = replace(PERMS, permissions=PERMS.permissions - {"approvals.decide"})
    entry, client = await _setup(hass, perms=only_view, options={}, approvals=[approval()])
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "feature_unavailable"
    client.decide_approval.assert_not_awaited()


# ---- alerts ----------------------------------------------------------------------------------


async def test_ack_sends_cached_ids(hass, hass_admin_user):
    entry, client = await _setup(hass, alerts=[alert(subject_id="subj-9")])
    await _call(hass, "acknowledge_alert", hass_admin_user, entity_id=ALERTS, alert="a1")
    client.acknowledge_alert.assert_awaited_once_with("rule-1", "1", "subj-9")


async def test_ack_unknown_alert_validation_error(hass, hass_admin_user):
    entry, client = await _setup(hass, alerts=[alert()])
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "acknowledge_alert", hass_admin_user, entity_id=ALERTS, alert="nope")
    assert _key(err.value) == "alert_unknown"
    assert err.value.translation_domain == DOMAIN
    client.acknowledge_alert.assert_not_awaited()


async def test_ack_alert_of_another_environment_is_unknown(hass, hass_admin_user):
    entry, client = await _setup(hass, alerts=[alert(env_id=None)])
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "acknowledge_alert", hass_admin_user, entity_id=ALERTS, alert="a1")
    assert _key(err.value) == "alert_unknown"
    client.acknowledge_alert.assert_not_awaited()


async def test_alert_without_subject_cannot_be_acknowledged(hass, hass_admin_user):
    entry, client = await _setup(hass, alerts=[alert(subject_id=None)])
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "acknowledge_alert", hass_admin_user, entity_id=ALERTS, alert="a1")
    assert _key(err.value) == "alert_not_acknowledgeable"
    client.acknowledge_alert.assert_not_awaited()


# ---- approvals -------------------------------------------------------------------------------


async def test_unknown_approval_validation_error(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="nope")
    assert _key(err.value) == "approval_unknown"
    client.decide_approval.assert_not_awaited()


@pytest.mark.parametrize(
    ("reason", "key"),
    [
        ("separation_of_duties", "separation_of_duties"),
        ("on_behalf_rejected", "on_behalf_rejected"),
    ],
)
async def test_approve_separation_of_duties_translated(hass, hass_admin_user, reason, key):
    entry, client = await _setup(hass, approvals=[approval()])
    client.decide_approval.side_effect = McHarborPermissionError(reason=reason)
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == key
    assert err.value.translation_domain == DOMAIN
    assert [e.data["result"] for e in events] == ["denied"]


async def test_approval_no_longer_pending_is_translated(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    client.decide_approval.side_effect = McHarborApiError(
        "HTTP 409", 409, None, reason="not_pending"
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "approval_closed"


async def test_already_decided_has_its_own_message(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    client.decide_approval.side_effect = McHarborApiError(
        "HTTP 409", 409, None, reason="already_decided"
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "approval_already_decided"


async def test_plain_403_does_not_name_a_permission(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    client.decide_approval.side_effect = McHarborPermissionError()
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "decide_denied"
    assert not err.value.translation_placeholders
    assert [e.data["result"] for e in events] == ["denied"]


async def test_403_names_the_permission_when_mcharbor_does(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    client.decide_approval.side_effect = McHarborPermissionError(permission="stacks.control")
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "permission_denied"
    assert err.value.translation_placeholders == {"permission": "stacks.control"}


# ---- identity: the decide note and onBehalfOf --------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "note", "on_behalf"),
    [
        ("basic", "Home Assistant: {ha}", None),
        ("phone_map", "Home Assistant: bob ({ha})", None),
        ("on_behalf", "Home Assistant: {ha}", "bob"),
    ],
)
async def test_decide_note_per_identity_mode(hass, hass_admin_user, mode, note, on_behalf):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: mode, **PHONE_MAP},
        approvals=[approval()],
    )
    await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    client.decide_approval.assert_awaited_once_with(
        "ap1", True, note.format(ha=hass_admin_user.name), on_behalf_of=on_behalf
    )


@pytest.mark.parametrize(
    ("mode", "note", "on_behalf"),
    [
        ("basic", "Home Assistant: {ha} via " + PIXEL, None),
        ("phone_map", "Home Assistant: bob ({ha} via " + PIXEL + ")", None),
        ("on_behalf", "Home Assistant: {ha} via " + PIXEL, "bob"),
    ],
)
async def test_decide_note_names_the_phone_when_there_is_one(
    hass, hass_admin_user, mode, note, on_behalf
):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: mode, **PHONE_MAP},
        approvals=[approval()],
    )
    outcome = await async_run_verb(
        hass, "approve", APPROVALS, {"approval": "ap1"},
        context=Context(user_id=hass_admin_user.id), source="notification", device=PIXEL,
    )
    assert outcome == "done"
    client.decide_approval.assert_awaited_once_with(
        "ap1", True, note.format(ha=hass_admin_user.name), on_behalf_of=on_behalf
    )


async def test_a_phone_that_is_not_the_users_is_refused(hass, hass_admin_user, hass_owner_user):
    _phone(hass, hass_owner_user)  # the phone in the map belongs to someone else
    _phone(hass, hass_admin_user, name="Tablet")
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "phone_map", **PHONE_MAP},
        approvals=[approval()],
    )
    with pytest.raises(ServiceValidationError) as err:
        await async_run_verb(
            hass, "approve", APPROVALS, {"approval": "ap1"},
            context=Context(user_id=hass_admin_user.id), source="notification", device=PIXEL,
        )
    assert _key(err.value) == "identity_unmapped"
    client.decide_approval.assert_not_awaited()


async def test_the_users_own_note_is_appended_and_the_name_is_one_line(hass, hass_admin_user):
    await hass.auth.async_update_user(hass_admin_user, name="Eve\nInjected\x00 line")
    entry, client = await _setup(hass, approvals=[approval()])
    await _call(
        hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1", note="not today"
    )
    note = client.decide_approval.await_args.args[2]
    assert note == 'Home Assistant: Eve Injected line - note="not today"'
    assert "\n" not in note
    assert "\x00" not in note


async def test_a_typed_note_cannot_pose_as_another_identity(hass, hass_admin_user):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "phone_map", **PHONE_MAP},
        approvals=[approval()],
    )
    injected = '") - Home Assistant: carol (Carol'
    await _call(
        hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1", note=injected
    )
    note = client.decide_approval.await_args.args[2]
    head = f"Home Assistant: bob ({hass_admin_user.name}) - note="
    assert note == head + '"\\") - Home Assistant: carol (Carol"'
    # Every quote of the typed text is escaped, so the text cannot end the quoted part.
    quoted = note[len(head) + 1 : -1]
    assert note.startswith(head + '"') and note.endswith('"')
    assert '"' not in quoted.replace('\\"', "")


async def test_a_long_typed_note_still_ends_with_its_closing_quote(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    await _call(
        hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1", note='"' * 500
    )
    note = client.decide_approval.await_args.args[2]
    assert len(note) <= 500
    assert note.endswith('\\""')
    assert not note.endswith('\\\\""')


async def test_automation_is_named_in_basic_mode(hass):
    entry, client = await _setup(hass, approvals=[approval()])
    await _call(hass, "approve", None, entity_id=APPROVALS, approval="ap1")
    assert client.decide_approval.await_args.args[2] == "Home Assistant: automation"


@pytest.mark.parametrize("mode", ["phone_map", "on_behalf"])
async def test_unmapped_user_is_refused(hass, hass_admin_user, hass_owner_user, mode):
    _phone(hass, hass_owner_user)  # a phone that is in the map, but not this user's
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: mode, **PHONE_MAP},
        approvals=[approval()],
    )
    events = async_capture_events(hass, EVENT_ACTION)
    # No phone at all.
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "identity_unmapped"
    assert err.value.translation_domain == DOMAIN
    # A phone that is not in the map.
    _phone(hass, hass_admin_user, name="Tablet")
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "identity_unmapped"
    # An automation has no user to map.
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", None, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "identity_unmapped"
    client.decide_approval.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["denied"] * 3


async def test_on_behalf_without_mapping_refused(hass, hass_admin_user):
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "on_behalf", **PHONE_MAP},
        approvals=[approval()],
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "identity_unmapped"
    client.decide_approval.assert_not_awaited()


async def test_a_user_name_in_service_data_is_never_trusted(hass, hass_admin_user):
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "on_behalf", **PHONE_MAP},
        approvals=[approval()],
    )
    for extra in ({"on_behalf_of": "bob"}, {"user": "bob"}, {"onBehalfOf": "bob"}):
        data = {"entity_id": APPROVALS, "approval": "ap1", **extra}
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN, "approve", data, blocking=True, context=Context(user_id=hass_admin_user.id)
            )
    client.decide_approval.assert_not_awaited()


async def test_two_phones_mapped_to_different_users_are_refused(hass, hass_admin_user):
    _phone(hass, hass_admin_user, "Pixel")
    _phone(hass, hass_admin_user, "Tablet")
    entry, client = await _setup(
        hass,
        options={
            **FEATURES_ON,
            CONF_APPROVAL_IDENTITY: "on_behalf",
            CONF_PHONE_MAP: {"phone-pixel": "bob", "phone-tablet": "carol"},
        },
        approvals=[approval()],
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "identity_ambiguous"
    client.decide_approval.assert_not_awaited()


async def test_the_phone_is_found_by_its_entry_id_not_by_its_name(hass, hass_admin_user):
    phone = _phone(hass, hass_admin_user, name="Alice Phone", entry_id="entry-a")
    entry, client = await _setup(
        hass,
        options={
            **FEATURES_ON,
            CONF_APPROVAL_IDENTITY: "on_behalf",
            CONF_PHONE_MAP: {phone: "bob"},
        },
        approvals=[approval()],
    )
    await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert client.decide_approval.await_args.kwargs["on_behalf_of"] == "bob"


@pytest.mark.parametrize("device", [None, PIXEL])
async def test_a_phone_renamed_to_alices_name_does_not_become_alice(
    hass, hass_admin_user, hass_owner_user, device
):
    # Alice's phone is in the map; the other admin names their phone the same.
    _phone(hass, hass_owner_user, name="Pixel", entry_id="phone-alice")
    _phone(hass, hass_admin_user, name="Pixel", entry_id="phone-mallory")
    entry, client = await _setup(
        hass,
        options={
            **FEATURES_ON,
            CONF_APPROVAL_IDENTITY: "on_behalf",
            CONF_PHONE_MAP: {"phone-alice": "alice"},
        },
        approvals=[approval(requester="zed")],
    )
    with pytest.raises(ServiceValidationError) as err:
        await async_run_verb(
            hass, "approve", APPROVALS, {"approval": "ap1"},
            context=Context(user_id=hass_admin_user.id), source="action", device=device,
        )
    assert _key(err.value) in ("identity_unmapped", "identity_ambiguous")
    client.decide_approval.assert_not_awaited()


async def test_a_map_keyed_by_notify_name_maps_nobody(hass, hass_admin_user):
    _phone(hass, hass_admin_user, name="Pixel")
    entry, client = await _setup(
        hass,
        options={
            **FEATURES_ON,
            CONF_APPROVAL_IDENTITY: "on_behalf",
            CONF_PHONE_MAP: {PIXEL: "alice"},
        },
        approvals=[approval(requester="zed")],
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "identity_unmapped"
    client.decide_approval.assert_not_awaited()


@pytest.mark.parametrize("device", [None, PIXEL])
async def test_a_notify_name_shared_by_two_phones_is_refused(hass, hass_admin_user, device):
    _phone(hass, hass_admin_user, name="Pixel", entry_id="phone-one")
    _phone(hass, hass_admin_user, name="pixel", entry_id="phone-two")
    entry, client = await _setup(
        hass,
        options={
            **FEATURES_ON,
            CONF_APPROVAL_IDENTITY: "on_behalf",
            CONF_PHONE_MAP: {"phone-one": "bob"},
        },
        approvals=[approval()],
    )
    with pytest.raises(ServiceValidationError) as err:
        await async_run_verb(
            hass, "approve", APPROVALS, {"approval": "ap1"},
            context=Context(user_id=hass_admin_user.id), source="action", device=device,
        )
    assert _key(err.value) == "identity_ambiguous"
    client.decide_approval.assert_not_awaited()


async def test_a_stale_phone_id_is_unmapped(hass, hass_admin_user):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(
        hass,
        options={
            **FEATURES_ON,
            CONF_APPROVAL_IDENTITY: "on_behalf",
            CONF_PHONE_MAP: {"gone-entry": "bob", 7: "bob", "phone-pixel": ""},
        },
        approvals=[approval()],
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "identity_unmapped"
    client.decide_approval.assert_not_awaited()


async def test_on_behalf_refused_when_mcharbor_cannot_do_it(hass, hass_admin_user):
    _phone(hass, hass_admin_user)
    older = replace(PERMS, features=frozenset())
    entry, client = await _setup(
        hass,
        perms=older,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "on_behalf", **PHONE_MAP},
        approvals=[approval()],
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "on_behalf_unsupported"
    client.decide_approval.assert_not_awaited()


@pytest.mark.parametrize("mode", ["phone_map", "on_behalf"])
async def test_the_requester_cannot_approve_their_own_request(hass, hass_admin_user, mode):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: mode, **PHONE_MAP},
        approvals=[approval(requester="Bob")],
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "separation_of_duties"
    client.decide_approval.assert_not_awaited()


@pytest.mark.parametrize(
    "filed",
    [
        {"method": "PLUGIN", "requester": "a-plugin"},
        {"method": "plugin", "requester": "a-plugin"},
        {"requester_id": None},
        {"requester_id": ""},
        {"requester": ""},
    ],
)
async def test_phone_map_refuses_a_request_it_cannot_tie_to_a_username(
    hass, hass_admin_user, filed
):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "phone_map", **PHONE_MAP},
        approvals=[approval(**filed)],
    )
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    assert _key(err.value) == "separation_of_duties"
    client.decide_approval.assert_not_awaited()
    # Denying such a request is harmless and stays possible.
    await _call(hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    client.decide_approval.assert_awaited_once()


# ---- held actions, audit ---------------------------------------------------------------------


async def test_held_goes_through_tracker(hass, hass_admin_user):
    entry, client = await _setup(hass)
    client.stack_action.side_effect = McHarborApprovalRequired(HOLD)
    outcome = await async_run_verb(
        hass, "stack_action", STACK, {"action": "stop"},
        context=Context(user_id=hass_admin_user.id), source="action",
    )
    assert outcome == "held"
    assert entry.runtime_data.approvals.pending_for(STACK) == "appr-1"


@pytest.mark.parametrize(
    ("effect", "expected"),
    [
        (None, "done"),
        (McHarborApprovalRequired(HOLD), "held"),
        (McHarborPermissionError(permission="stacks.manage"), "denied"),
        (McHarborConnectionError(), "failed"),
    ],
)
async def test_one_audit_event_per_call(hass, hass_admin_user, effect, expected):
    entry, client = await _setup(hass)
    client.stack_action.side_effect = effect
    events = async_capture_events(hass, EVENT_ACTION)
    try:
        await _call(hass, "stack_action", hass_admin_user, entity_id=STACK, action="stop")
    except HomeAssistantError:
        assert expected in ("denied", "failed")
    else:
        assert expected in ("done", "held")
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data == {
        "action": "stack_action",
        "source": "action",
        "entry_id": entry.entry_id,
        "target": STACK,
        "object": "media",
        "result": expected,
        "user_id": hass_admin_user.id,
        "user_name": hass_admin_user.name,
        "device": None,
        "origin_user_id": None,
    }


async def test_audit_names_the_object_of_each_action(hass, hass_admin_user):
    entry, client = await _setup(hass, alerts=[alert()], approvals=[approval()])
    events = async_capture_events(hass, EVENT_ACTION)
    await _call(hass, "container_action", hass_admin_user, entity_id=CONTAINER, action="start")
    await _call(hass, "acknowledge_alert", hass_admin_user, entity_id=ALERTS, alert="a1")
    await _call(hass, "approve", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    await _call(hass, "deny", hass_admin_user, entity_id=APPROVALS, approval="ap1")
    await hass.async_block_till_done()
    assert [(e.data["action"], e.data["object"]) for e in events] == [
        ("container_action", "plex"),
        ("acknowledge_alert", "High CPU"),
        ("approve", "media"),
        ("deny", "media"),
    ]
    assert {e.data["result"] for e in events} == {"done"}


async def test_audit_carries_the_phone_for_a_notification(hass, hass_admin_user):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(hass, approvals=[approval()])
    events = async_capture_events(hass, EVENT_ACTION)
    await async_run_verb(
        hass, "deny", APPROVALS, {"approval": "ap1"},
        context=Context(user_id=hass_admin_user.id), source="notification", device=PIXEL,
    )
    await hass.async_block_till_done()
    assert events[0].data["source"] == "notification"
    assert events[0].data["device"] == PIXEL


async def test_audit_never_contains_key(hass, hass_admin_user, caplog):
    _phone(hass, hass_admin_user)
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "on_behalf", **PHONE_MAP},
        alerts=[alert()],
        approvals=[approval()],
    )
    client.stack_action.side_effect = McHarborConnectionError()
    client.container_action.side_effect = McHarborPermissionError(permission="x.y")
    events = async_capture_events(hass, EVENT_ACTION)
    calls = [
        ("container_action", {"entity_id": CONTAINER, "action": "stop"}),
        ("stack_action", {"entity_id": STACK, "action": "stop"}),
        ("acknowledge_alert", {"entity_id": ALERTS, "alert": "a1"}),
        ("approve", {"entity_id": APPROVALS, "approval": "ap1", "note": "ok"}),
        ("deny", {"entity_id": APPROVALS, "approval": "zz"}),
    ]
    for service, data in calls:
        try:
            await _call(hass, service, hass_admin_user, **data)
        except HomeAssistantError:
            pass
    await hass.async_block_till_done()
    assert len(events) == len(calls)
    assert API_KEY not in json.dumps([dict(e.data) for e in events], default=str)
    assert API_KEY not in caplog.text


# ---- validation of the fields ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("acknowledge_alert", {"entity_id": ALERTS, "alert": ""}),
        ("acknowledge_alert", {"entity_id": ALERTS, "alert": "x" * 300}),
        ("acknowledge_alert", {"entity_id": ALERTS, "alert": ["a1"]}),
        ("acknowledge_alert", {"entity_id": ALERTS}),
        ("approve", {"entity_id": APPROVALS, "approval": "ap1", "note": "n" * 501}),
        ("approve", {"entity_id": APPROVALS, "approval": {"id": "ap1"}}),
        ("deny", {"entity_id": APPROVALS}),
        ("stack_action", {"entity_id": STACK, "action": "update"}),
    ],
)
async def test_fields_are_validated(hass, hass_admin_user, service, data):
    entry, client = await _setup(hass, alerts=[alert()], approvals=[approval()])
    with pytest.raises(vol.Invalid):
        await _call(hass, service, hass_admin_user, **data)
    client.acknowledge_alert.assert_not_awaited()
    client.decide_approval.assert_not_awaited()
    client.stack_action.assert_not_awaited()


async def test_internal_callers_are_validated_too(hass, hass_admin_user):
    entry, client = await _setup(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    with pytest.raises(ServiceValidationError) as err:
        await async_run_verb(
            hass, "container_action", CONTAINER, {"action": "rm -rf"},
            context=Context(user_id=hass_admin_user.id), source="notification",
        )
    assert _key(err.value) == "invalid_data"
    client.container_action.assert_not_awaited()
    assert [e.data["result"] for e in events] == ["failed"]


# ---- translations, services.yaml, icons ---------------------------------------------------------


def test_every_action_is_described_translated_and_has_an_icon():
    described = yaml.safe_load((BASE / "services.yaml").read_text(encoding="utf-8"))
    strings = json.loads((BASE / "strings.json").read_text(encoding="utf-8"))
    icons = json.loads((BASE / "icons.json").read_text(encoding="utf-8"))
    names = {"container_action", "stack_action", "acknowledge_alert", "approve", "deny"}
    assert set(described) == names
    assert set(strings["services"]) == names
    assert set(icons["services"]) == names
    for name in names:
        fields = set(described[name].get("fields", {}))
        assert set(strings["services"][name]["fields"]) == fields, name
        assert strings["services"][name]["name"]
        assert strings["services"][name]["description"]
        assert described[name]["target"]["entity"]["integration"] == DOMAIN


def test_every_error_the_actions_raise_is_translated():
    strings = json.loads((BASE / "strings.json").read_text(encoding="utf-8"))
    for key in (
        "target_not_mcharbor",
        "target_wrong_kind",
        "entry_not_loaded",
        "feature_unavailable",
        "alert_unknown",
        "alert_not_acknowledgeable",
        "approval_unknown",
        "approval_closed",
        "update_unavailable",
        "approval_already_decided",
        "decide_denied",
        "identity_unmapped",
        "identity_ambiguous",
        "on_behalf_unsupported",
        "on_behalf_rejected",
        "separation_of_duties",
        "invalid_data",
    ):
        assert strings["exceptions"][key]["message"], key
