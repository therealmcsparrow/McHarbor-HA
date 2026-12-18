"""Tests for the alerts event entity."""

from __future__ import annotations

from dataclasses import replace

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.mcharbor.api.models import AlertEvent
from custom_components.mcharbor.const import CONF_FEATURES, EVENT_ALERT
from tests._setup import NARROW, make_client, make_entry, result, setup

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
