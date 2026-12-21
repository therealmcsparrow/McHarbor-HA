"""A call with no user is refused when a non-admin started the automation or script."""

from __future__ import annotations

import asyncio
import logging

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, MATCH_ALL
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
from tests._setup import patched, result
from tests.test_services import (
    ALERTS,
    APPROVALS,
    FEATURES_ON,
    PERMS,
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
async def test_a_script_calling_a_script_is_refused(hass, service):
    """A script reuses its caller's context, so this is one hop, not two."""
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


RELEASE = "release"
NOISE = "noise"


async def _noop(call):
    return None


async def _waiting(hass, service="approve"):
    """An automation that waits for RELEASE, then runs `service`; and a cheap `noise` one."""
    hass.services.async_register("probe", "noop", _noop)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "approver",
                    "trigger": {"platform": "event", "event_type": START},
                    "action": [
                        {"wait_for_trigger": {"platform": "event", "event_type": RELEASE}},
                        {"service": f"{DOMAIN}.{service}", "data": VERBS[service]},
                    ],
                },
                {
                    "alias": "noise",
                    "mode": "parallel",
                    "max": 10000,
                    "trigger": {"platform": "event", "event_type": NOISE},
                    "action": {"service": "probe.noop"},
                },
            ]
        },
    )
    await hass.async_block_till_done()


async def _start_waiting(hass, user):
    context = Context(user_id=user.id)
    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "automation.approver"}, context=context
    )
    for _ in range(20):
        await asyncio.sleep(0)


async def _release(hass):
    hass.bus.async_fire(RELEASE)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_an_event_a_non_admin_fired_is_refused(hass, hass_admin_user):
    """The phone app's webhook fires any event with the phone user's context."""
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    hass.bus.async_fire(START, context=Context(user_id=bob.id))
    await hass.async_block_till_done(wait_background_tasks=True)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]
    hass.bus.async_fire(START, context=Context(user_id=hass_admin_user.id))
    await hass.async_block_till_done(wait_background_tasks=True)
    client.decide_approval.assert_awaited_once()


async def test_a_flood_of_plain_calls_does_not_evict_a_waiting_chain(hass, caplog):
    entry, client = await _setup(hass, approvals=[approval()])
    await _waiting(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _start_waiting(hass, bob)
    for _ in range(5000):
        await hass.services.async_call(
            "probe", "noop", {}, blocking=True, context=Context(user_id=bob.id)
        )
    with caplog.at_level(logging.WARNING):
        await _release(hass)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]
    # Traced to Bob through the chain, not refused as a lost chain.
    assert [e.data["origin_user_id"] for e in events] == [bob.id]
    assert _origin_warnings(caplog) == []


async def test_dropping_a_non_admin_chain_by_size_refuses_until_it_would_expire(hass, caplog):
    entry, client = await _setup(hass, approvals=[approval()])
    await _waiting(hass)
    hass.data[origin._RUNNING].tracker = OriginTracker(max_size=6)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _start_waiting(hass, bob)
    for _ in range(10):  # each run of a noise automation is a chain of its own
        await hass.services.async_call(
            "automation",
            "trigger",
            {"entity_id": "automation.noise"},
            blocking=True,
            context=Context(user_id=bob.id),
        )
    with caplog.at_level(logging.WARNING):
        await _release(hass)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]
    warnings = [
        r
        for r in caplog.records
        if r.name == "custom_components.mcharbor.origin" and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1


async def test_dropping_an_admins_chain_by_size_does_not_refuse(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    await _waiting(hass)
    hass.data[origin._RUNNING].tracker = OriginTracker(max_size=6)
    await _start_waiting(hass, hass_admin_user)
    for _ in range(10):
        await hass.services.async_call(
            "automation",
            "trigger",
            {"entity_id": "automation.noise"},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
    await _release(hass)
    client.decide_approval.assert_awaited_once()


async def _say(hass, entity_id, speaker=None):
    """Run an automation the way `conversation/trigger.py` does when a sentence matches.

    The test image has no `hassil`, so the conversation component cannot load. What the
    component does is `hass.async_run_hass_job(job, {"trigger": {...}})` with no context,
    which reaches the automation as `async_trigger(run_variables, context=None)`. The
    trigger holds `user_input.as_dict()`, whose context names the speaker (None from a
    voice satellite).
    """
    user_input = {
        "text": "approve the thing",
        "context": Context(user_id=speaker.id if speaker else None).as_dict(),
        "conversation_id": None,
        "device_id": None,
        "satellite_id": None,
        "language": "en",
        "agent_id": "conversation.home_assistant",
        "extra_system_prompt": None,
    }
    entity = hass.data["automation"].get_entity(entity_id)
    await entity.async_trigger(
        {
            "trigger": {
                "id": "0",
                "idx": "0",
                "alias": None,
                "platform": "conversation",
                "sentence": "approve the thing",
                "slots": {},
                "user_input": user_input,
            }
        }
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_a_sentence_from_an_admin_runs(hass, hass_admin_user):
    """The sentence trigger's variables name the logged-in user who said it."""
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _say(hass, "automation.approver", hass_admin_user)
    client.decide_approval.assert_awaited_once()
    assert [e.data["origin_user_id"] for e in events] == [hass_admin_user.id]


async def test_a_sentence_from_a_non_admin_is_refused(hass):
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _say(hass, "automation.approver", bob)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]


async def test_an_automation_started_by_an_admins_sentence_automation_runs(
    hass, hass_admin_user
):
    entry, client = await _setup(hass, approvals=[approval()])
    await _two_automations(hass)
    await _say(hass, "automation.a", hass_admin_user)
    client.decide_approval.assert_awaited_once()


async def test_a_sentence_trigger_is_refused(hass):
    """From a voice satellite the sentence has no user; the speaker is unknown."""
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _say(hass, "automation.approver")
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]


async def test_an_automation_started_by_a_sentence_automation_is_refused(hass):
    entry, client = await _setup(hass, approvals=[approval()])
    await _two_automations(hass)
    await _say(hass, "automation.a")
    _untouched(client)


async def test_the_audit_event_names_the_origin_user(hass, hass_admin_user):
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _as(hass, bob, "automation", "trigger", entity_id="automation.approver")
    await _as(hass, hass_admin_user, "automation", "trigger", entity_id="automation.approver")
    direct = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        DOMAIN, "approve", VERBS["approve"], blocking=True, context=direct
    )
    hass.bus.async_fire(START)  # nobody started it
    await hass.async_block_till_done(wait_background_tasks=True)
    seen = [(e.data["result"], e.data["user_id"], e.data["origin_user_id"]) for e in events]
    assert seen == [
        ("denied", None, bob.id),
        ("done", None, hass_admin_user.id),
        ("done", hass_admin_user.id, None),
        ("done", None, None),
    ]


async def _two_automations(hass):
    """Automation `a` triggers automation `b`, which approves."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "alias": "a",
                    "trigger": {"platform": "event", "event_type": "never"},
                    "action": {
                        "service": "automation.trigger",
                        "target": {"entity_id": "automation.b"},
                    },
                },
                {
                    "alias": "b",
                    "trigger": {"platform": "event", "event_type": "never"},
                    "action": {"service": f"{DOMAIN}.approve", "data": VERBS["approve"]},
                },
            ]
        },
    )
    await hass.async_block_till_done()


async def test_a_chain_through_two_automations_is_refused(hass):
    """non-admin -> automation.trigger A -> A triggers B -> B approves: two automation hops."""
    entry, client = await _setup(hass, approvals=[approval()])
    await _two_automations(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    await _as(hass, bob, "automation", "trigger", entity_id="automation.a")
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]


# ---- the listener and the map ----------------------------------------------------------------


def _listening(hass):
    return hass.bus.async_listeners().get(MATCH_ALL, 0)


async def test_tracking_starts_with_the_domain_and_outlives_the_entry(hass):
    before = _listening(hass)
    entry, client = await _setup(hass)
    assert origin._RUNNING in hass.data
    assert _listening(hass) == before + 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert origin._RUNNING in hass.data
    assert _listening(hass) == before + 1


async def test_tracking_stops_when_home_assistant_stops(hass):
    before = _listening(hass)
    entry, client = await _setup(hass)
    assert _listening(hass) == before + 1
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert _listening(hass) == before
    assert origin._RUNNING not in hass.data


async def test_tracking_is_started_once(hass):
    before = _listening(hass)
    async_track_origins(hass)
    async_track_origins(hass)
    assert _listening(hass) == before + 1


async def test_a_chain_started_while_the_entry_is_unloaded_is_still_traced(hass):
    """Across an options reload (unload, then load) the map is kept."""
    entry, client = await _setup(hass, approvals=[approval()])
    await _waiting(hass)
    bob = await _non_admin(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    await _start_waiting(hass, bob)
    with patched(client, validation=result(perms=PERMS)):
        # No `async_block_till_done` here: the waiting automation would never let it return.
        assert await hass.config_entries.async_setup(entry.entry_id)
    events = async_capture_events(hass, EVENT_ACTION)
    hass.bus.async_fire(RELEASE)
    await hass.async_block_till_done(wait_background_tasks=True)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]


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


def test_a_record_keeps_its_origin_when_its_ancestors_are_gone():
    tracker = OriginTracker(max_size=2)
    started = Context(user_id="u1")
    script = Context(parent_id=started.id)
    automation = Context(parent_id=script.id)
    for context in (started, script, automation):
        tracker.note(context)
    assert len(tracker) == 2  # `started` was dropped
    assert tracker.origin_user_id(Context(parent_id=automation.id)) == "u1"
    assert tracker.origin_user_id(automation) == "u1"


def test_size_eviction_drops_plain_calls_before_chains():
    tracker = OriginTracker(max_size=4)
    started = Context(user_id="u1")
    script = Context(parent_id=started.id)
    tracker.note(started)
    tracker.note(script)
    for i in range(50):
        tracker.note(Context(user_id=f"p{i}"))
    assert len(tracker) == 4
    assert tracker.origin_user_id(Context(parent_id=script.id)) == "u1"
    assert tracker.origin_user_id(Context(parent_id=started.id)) == "u1"
    assert "u1" not in tracker.lost_origins()  # the chain survived; only plain calls were lost


def test_a_dropped_chain_is_lost_until_it_would_have_expired():
    now = [0.0]
    tracker = OriginTracker(clock=lambda: now[0], max_size=2, max_age=60)
    first = Context(user_id="u1")
    second = Context(parent_id=first.id)
    tracker.note(first)
    tracker.note(second)
    now[0] = 10
    third = Context(user_id="u2")
    fourth = Context(parent_id=third.id)
    tracker.note(third)
    tracker.note(fourth)
    assert tracker.origin_user_id(Context(parent_id=second.id)) is None
    assert tracker.lost_origins() == {"u1"}
    now[0] = 59
    assert tracker.lost_origins() == {"u1"}
    now[0] = 61
    assert tracker.lost_origins() == set()


def test_dropping_an_unexpired_plain_call_is_a_loss():
    tracker = OriginTracker(max_size=1)
    tracker.note(Context(user_id="u1"))
    tracker.note(Context(user_id="u2"))
    assert tracker.lost_origins() == {"u1"}


def test_dropping_an_unexpired_sentence_record_is_a_loss():
    tracker = OriginTracker(max_size=1)
    tracker.note(Context(), sentence=True)
    tracker.note(Context(user_id="u2"))
    assert tracker.lost_origins() == {origin.SENTENCE_ORIGIN}


def test_dropping_an_expired_plain_call_is_not_a_loss():
    now = [0.0]
    tracker = OriginTracker(clock=lambda: now[0], max_size=1, max_age=60)
    tracker.note(Context(user_id="u1"))
    now[0] = 61
    tracker.note(Context(user_id="u2"))
    assert tracker.lost_origins() == set()


# ---- a flood of user actions ------------------------------------------------------------------


async def _flood(hass, user, count=4200):
    for _ in range(count):
        hass.bus.async_fire("flood", context=Context(user_id=user.id))
    await hass.async_block_till_done()


def _origin_warnings(caplog):
    return [
        r
        for r in caplog.records
        if r.name == "custom_components.mcharbor.origin" and r.levelno == logging.WARNING
    ]


async def test_a_flooded_out_toggle_a_non_admin_made_is_refused(hass, hass_admin_user, caplog):
    """An admin automation watching a toggle (`for:`) has the toggle's context as parent."""
    entry, client = await _setup(hass, approvals=[approval()])
    await _build(hass)
    bob = await _non_admin(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    toggle = Context(user_id=bob.id)
    hass.bus.async_fire("toggle", context=toggle)
    await _flood(hass, hass_admin_user)
    with caplog.at_level(logging.WARNING):
        hass.bus.async_fire(START, context=Context(parent_id=toggle.id))
        await hass.async_block_till_done(wait_background_tasks=True)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]
    assert len(_origin_warnings(caplog)) == 1


async def test_a_flooded_out_sentence_run_that_waits_is_refused(hass, hass_admin_user, caplog):
    entry, client = await _setup(hass, approvals=[approval()])
    await _waiting(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    entity = hass.data["automation"].get_entity("automation.approver")
    # A background task: `async_block_till_done` in `_flood` must not wait for the run.
    hass.async_create_background_task(
        entity.async_trigger({"trigger": {"platform": "conversation", "sentence": "go"}}),
        "sentence run",
    )
    for _ in range(20):
        await asyncio.sleep(0)
    await _flood(hass, hass_admin_user)
    with caplog.at_level(logging.WARNING):
        await _release(hass)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]
    assert len(_origin_warnings(caplog)) == 1


async def test_without_variables_cv_the_integration_loads_and_fails_closed(
    hass, monkeypatch, caplog
):
    """If Home Assistant moves `variables_cv`, a run with no parent context counts as a sentence."""
    monkeypatch.setattr(origin, "variables_cv", None)
    with caplog.at_level(logging.WARNING):
        entry, client = await _setup(hass, approvals=[approval()])
    assert origin._RUNNING in hass.data
    await _build(hass)
    events = async_capture_events(hass, EVENT_ACTION)
    # A run with no context at all, as a sentence (or a time trigger) starts it.
    entity = hass.data["automation"].get_entity("automation.approver")
    await entity.async_trigger({"trigger": {"platform": "time"}})
    await hass.async_block_till_done(wait_background_tasks=True)
    _untouched(client)
    assert [e.data["result"] for e in events] == ["denied"]
    assert len(_origin_warnings(caplog)) == 1
