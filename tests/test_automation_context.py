"""A call with no user is refused when a non-admin started the automation or script."""

from __future__ import annotations

import pytest
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.mcharbor import origin
from custom_components.mcharbor.const import (
    CONF_APPROVAL_IDENTITY,
    DOMAIN,
    EVENT_ACTION,
)
from custom_components.mcharbor.origin import OriginTracker, async_track_origins
from tests.test_services import (
    ALERTS,
    APPROVALS,
    FEATURES_ON,
    PHONE_MAP,
    _setup,
    alert,
    approval,
)

START = "go"
VERBS = {
    "approve": {"entity_id": APPROVALS, "approval": "ap1"},
    "deny": {"entity_id": APPROVALS, "approval": "ap1"},
    "acknowledge_alert": {"entity_id": ALERTS, "alert": "a1"},
}


async def _non_admin(hass):
    # The first user of an auth store is its owner, and an owner is an administrator.
    if await hass.auth.async_get_owner() is None:
        await hass.auth.async_create_user("Owner", group_ids=["system-admin"])
    # The system-users group may control every entity, so automation.trigger is allowed.
    return await hass.auth.async_create_user("Bob", group_ids=["system-users"])


async def _build(hass, service="approve"):
    """An automation that runs `service`, and a script that triggers that automation."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "alias": "approver",
                "trigger": {"platform": "event", "event_type": START},
                "action": {"service": f"{DOMAIN}.{service}", "data": VERBS[service]},
            }
        },
    )
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "starter": {
                    "sequence": [
                        {
                            "service": "automation.trigger",
                            "target": {"entity_id": "automation.approver"},
                        }
                    ]
                },
                "outer": {"sequence": [{"service": "script.starter"}]},
            }
        },
    )
    await hass.async_block_till_done()


async def _as(hass, user, domain, service, **data):
    context = Context(user_id=user.id) if user is not None else Context()
    await hass.services.async_call(domain, service, data, blocking=True, context=context)
    await hass.async_block_till_done(wait_background_tasks=True)


def _untouched(client):
    client.decide_approval.assert_not_awaited()
    client.acknowledge_alert.assert_not_awaited()


@pytest.mark.parametrize("service", ["approve", "deny", "acknowledge_alert"])
async def test_non_admin_triggering_the_automation_is_refused(hass, service):
    entry, client = await _setup(hass, alerts=[alert()], approvals=[approval()])
    await _build(hass, service)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _as(hass, bob, "automation", "trigger", entity_id="automation.approver")
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]


async def test_non_admin_starting_a_script_is_refused(hass):
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _as(hass, bob, "script", "starter")
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]


@pytest.mark.parametrize("service", ["approve", "acknowledge_alert"])
async def test_a_longer_chain_is_refused(hass, service):
    """non-admin -> script -> script -> automation -> action."""
    entry, client = await _setup(hass, alerts=[alert()], approvals=[approval()])
    await _build(hass, service)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _as(hass, bob, "script", "outer")
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]


async def test_admin_triggering_the_automation_is_allowed(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    await _as(hass, hass_admin_user, "script", "outer")
    client.decide_approval.assert_awaited_once()
    assert client.decide_approval.await_args.args[2] == "Home Assistant: automation"


async def test_acknowledge_by_an_admins_automation_is_allowed(hass, hass_admin_user):
    entry, client = await _setup(hass, alerts=[alert()])
    await _build(hass, "acknowledge_alert")
    await _as(hass, hass_admin_user, "automation", "trigger", entity_id="automation.approver")
    client.acknowledge_alert.assert_awaited_once()


async def test_an_automation_nobody_started_still_runs(hass):
    """A time or state trigger has no user in its chain; unknown is not proof of non-admin."""
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    hass.bus.async_fire(START)
    await hass.async_block_till_done(wait_background_tasks=True)
    client.decide_approval.assert_awaited_once()
    assert client.decide_approval.await_args.args[2] == "Home Assistant: automation"


async def test_a_non_admin_chain_is_refused_in_phone_map_mode_too(hass, hass_admin_user):
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "phone_map", **PHONE_MAP},
        approvals=[approval()],
    )
    await _build(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _as(hass, bob, "automation", "trigger", entity_id="automation.approver")
    # An administrator's chain still fails later: an automation has no user to map.
    await _as(hass, hass_admin_user, "automation", "trigger", entity_id="automation.approver")
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied", "denied"]


async def test_a_direct_call_without_a_user_or_chain_in_phone_map_mode_is_unmapped(hass):
    entry, client = await _setup(
        hass,
        options={**FEATURES_ON, CONF_APPROVAL_IDENTITY: "phone_map", **PHONE_MAP},
        approvals=[approval()],
    )
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "approve", VERBS["approve"], blocking=True, context=Context()
        )
    assert err.value.translation_key == "identity_unmapped"


# ---- the listener and the map ----------------------------------------------------------------


async def test_unload_removes_the_listeners(hass):
    def count():
        listeners = hass.bus.async_listeners()
        return {name: listeners.get(name, 0) for name in origin._EVENTS}

    before = count()
    entry, client = await _setup(hass)
    assert origin._RUNNING in hass.data
    assert all(count()[name] == before[name] + 1 for name in origin._EVENTS)
    assert EVENT_CALL_SERVICE in origin._EVENTS
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert count() == before
    assert origin._RUNNING not in hass.data


async def test_listeners_are_shared_and_released_by_the_last_user(hass):
    first = async_track_origins(hass)
    second = async_track_origins(hass)
    running = hass.data[origin._RUNNING]
    first()
    first()  # a second release of the same handle changes nothing
    assert origin._RUNNING in hass.data
    second()
    assert origin._RUNNING not in hass.data
    assert running.unsubs == []


def test_the_map_evicts_the_oldest_entries():
    tracker = OriginTracker(max_size=3)
    contexts = [Context(user_id=f"u{i}") for i in range(5)]
    for context in contexts:
        tracker.note(context)
    assert len(tracker) == 3
    child = Context(parent_id=contexts[0].id)
    assert tracker.origin_user_id(child) is None  # evicted
    assert tracker.origin_user_id(Context(parent_id=contexts[4].id)) == "u4"


def test_the_map_forgets_old_entries():
    now = [0.0]
    tracker = OriginTracker(clock=lambda: now[0], max_age=60)
    started = Context(user_id="u1")
    tracker.note(started)
    now[0] = 59
    assert tracker.origin_user_id(Context(parent_id=started.id)) == "u1"
    now[0] = 61
    assert tracker.origin_user_id(Context(parent_id=started.id)) is None
    assert len(tracker) == 0


def test_only_chains_with_a_user_are_remembered():
    tracker = OriginTracker()
    tracker.note(Context())  # a time trigger
    tracker.note(Context(parent_id="unknown"))
    assert len(tracker) == 0
    started = Context(user_id="u1")
    script = Context(parent_id=started.id)
    automation = Context(parent_id=script.id)
    tracker.note(started)
    tracker.note(script)
    assert len(tracker) == 2
    assert tracker.origin_user_id(automation) == "u1"
    assert tracker.origin_user_id(Context()) is None
