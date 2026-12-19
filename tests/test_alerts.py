"""Tests for the alerts coordinator, events, notifications and the sensor."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
    async_get_persistent_notifications,
)

from custom_components.mcharbor.alerts import AlertsCoordinator
from custom_components.mcharbor.api.errors import McHarborConnectionError, McHarborPermissionError
from custom_components.mcharbor.api.models import AlertEvent
from custom_components.mcharbor.const import (
    ALERT_POLL_INTERVAL,
    CONF_ALERT_NOTIFICATIONS,
    CONF_FEATURES,
    EVENT_ALERT,
)
from custom_components.mcharbor.diagnostics import async_get_config_entry_diagnostics
from tests._setup import NARROW, env, make_client, make_entry, result, setup

ALERTS = replace(NARROW, permissions=NARROW.permissions | {"alerts.view"})
SENSOR = "sensor.local_firing_alerts"


def alert(
    aid="a1", env_id="1", name="High CPU", subject="plex", severity="critical", msg="CPU 99%"
):
    return AlertEvent(
        id=aid,
        alert_id="rule-1",
        alert_name=name,
        environment_id=env_id,
        subject_name=subject,
        state="firing",
        severity=severity,
        message=msg,
        created_at="2026-12-05T10:00:00Z",
    )


def _client(alerts=None, envs=None):
    client = make_client(envs=envs)
    client.get_firing_alerts.return_value = alerts if alerts is not None else []
    return client


async def _setup(hass, client, options=None, perms=ALERTS, envs=None):
    entry = make_entry()
    entry.add_to_hass(hass)
    if options:
        hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await setup(hass, entry, client, validation=result(perms=perms, envs=envs))
    return entry


async def _refresh(hass, entry):
    await entry.runtime_data.alerts.async_refresh()
    await hass.async_block_till_done()


async def test_alerts_poll_with_sensor_disabled(hass, freezer):
    events = async_capture_events(hass, EVENT_ALERT)
    entry = make_entry()
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor",
        "mcharbor",
        "inst-1_1_firing_alerts",
        config_entry=entry,
        suggested_object_id="local_firing_alerts",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    client = _client()
    await setup(hass, entry, client, validation=result(perms=ALERTS))
    assert hass.states.get(SENSOR) is None  # nothing listens through the sensor
    calls = client.get_firing_alerts.await_count
    for _ in range(3):
        freezer.tick(timedelta(seconds=ALERT_POLL_INTERVAL.total_seconds() + 1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    assert client.get_firing_alerts.await_count > calls
    client.get_firing_alerts.return_value = [alert()]
    freezer.tick(timedelta(seconds=ALERT_POLL_INTERVAL.total_seconds() + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert [e.data["state"] for e in events] == ["firing"]


async def test_first_load_fires_nothing(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client([alert()])
    entry = await _setup(hass, client)
    assert events == []
    assert async_get_persistent_notifications(hass) == {}
    assert hass.states.get(SENSOR).state == "1"
    assert isinstance(entry.runtime_data.alerts, AlertsCoordinator)


async def test_new_alert_fires_event_and_notification(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client()
    entry = await _setup(hass, client)
    client.get_firing_alerts.return_value = [alert()]
    await _refresh(hass, entry)
    assert len(events) == 1
    assert events[0].data == {
        "alert_name": "High CPU",
        "severity": "critical",
        "environment": "Local",
        "subject": "plex",
        "message": "CPU 99%",
        "state": "firing",
        "url": "http://mcharbor.local/oncall/alerts",
    }
    note = async_get_persistent_notifications(hass)["mcharbor_alert_a1"]
    assert "High CPU" in note["message"]
    # Same alert on the next refresh: nothing new.
    await _refresh(hass, entry)
    assert len(events) == 1


async def test_resolved_alert_fires_resolved_and_dismisses(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client()
    entry = await _setup(hass, client)
    client.get_firing_alerts.return_value = [alert()]
    await _refresh(hass, entry)
    client.get_firing_alerts.return_value = []
    await _refresh(hass, entry)
    assert [e.data["state"] for e in events] == ["firing", "resolved"]
    assert events[1].data["alert_name"] == "High CPU"
    assert "mcharbor_alert_a1" not in async_get_persistent_notifications(hass)
    assert hass.states.get(SENSOR).state == "0"


async def test_notifications_off_still_fires_events(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client()
    entry = await _setup(hass, client, options={CONF_ALERT_NOTIFICATIONS: False})
    client.get_firing_alerts.return_value = [alert()]
    await _refresh(hass, entry)
    assert len(events) == 1
    assert async_get_persistent_notifications(hass) == {}


async def test_alerts_filtered_to_selected_envs(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client(envs=[env("1"), env("2", "Other")])
    entry = await _setup(hass, client, envs=[env("1"), env("2", "Other")])
    client.get_firing_alerts.return_value = [alert("a1", "1"), alert("a2", "2")]
    await _refresh(hass, entry)
    assert list(entry.runtime_data.alerts.data) == ["a1"]
    assert [e.data["environment"] for e in events] == ["Local"]


async def test_no_alerts_coordinator_without_permission(hass):
    client = _client([alert()])
    entry = await _setup(hass, client, perms=NARROW)
    assert entry.runtime_data.alerts is None
    client.get_firing_alerts.assert_not_called()
    assert hass.states.get(SENSOR) is None
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", "mcharbor", "inst-1_1_firing_alerts") is None


async def test_alerts_feature_off_creates_no_coordinator_polls_nothing_fires_nothing(
    hass, freezer
):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client([alert()])
    entry = await _setup(hass, client, options={CONF_FEATURES: {"alerts": False}})
    assert entry.state.name == "LOADED"
    assert entry.runtime_data.alerts is None
    client.get_firing_alerts.assert_not_called()
    assert hass.states.get(SENSOR) is None
    for _ in range(3):
        freezer.tick(timedelta(seconds=ALERT_POLL_INTERVAL.total_seconds() + 1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    client.get_firing_alerts.assert_not_called()
    assert events == []
    assert async_get_persistent_notifications(hass) == {}


async def test_alerts_feature_on_by_default_keeps_polling(hass, freezer):
    client = _client()
    entry = await _setup(hass, client)
    assert isinstance(entry.runtime_data.alerts, AlertsCoordinator)
    calls = client.get_firing_alerts.await_count
    freezer.tick(timedelta(seconds=ALERT_POLL_INTERVAL.total_seconds() + 1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert client.get_firing_alerts.await_count > calls


async def test_diagnostics_without_alerts_coordinator(hass):
    entry = await _setup(hass, _client(), options={CONF_FEATURES: {"alerts": False}})
    info = await async_get_config_entry_diagnostics(hass, entry)
    assert info["mcharbor"]["alerts"] == {
        "present": False,
        "last_update_success": None,
        "firing": 0,
    }


async def test_firing_alerts_sensor_count_and_attributes(hass):
    client = _client(
        [alert("a1", msg="CPU 99%"), alert("a2", name="Disk", subject="db", severity="warning")]
    )
    await _setup(hass, client)
    state = hass.states.get(SENSOR)
    assert state.state == "2"
    assert state.attributes["alerts"] == [
        {"name": "High CPU", "severity": "critical", "subject": "plex", "message": "CPU 99%"},
        {"name": "Disk", "severity": "warning", "subject": "db", "message": "CPU 99%"},
    ]


async def test_failed_refresh_does_not_resolve(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client([alert()])
    entry = await _setup(hass, client)
    client.get_firing_alerts.side_effect = McHarborConnectionError("boom")
    await _refresh(hass, entry)
    assert events == []
    assert hass.states.get(SENSOR).state == STATE_UNAVAILABLE
    client.get_firing_alerts.side_effect = None
    client.get_firing_alerts.return_value = [alert()]
    await _refresh(hass, entry)
    assert events == []
    assert hass.states.get(SENSOR).state == "1"


async def test_failure_on_first_refresh_still_seeds_later(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client()
    client.get_firing_alerts.side_effect = McHarborConnectionError("boom")
    entry = await _setup(hass, client)
    assert entry.state.name == "LOADED"
    assert hass.states.get("sensor.local_containers_running").state != STATE_UNAVAILABLE
    client.get_firing_alerts.side_effect = None
    client.get_firing_alerts.return_value = [alert()]
    await _refresh(hass, entry)
    assert events == []  # first successful refresh seeds
    assert hass.states.get(SENSOR).state == "1"


async def test_permission_error_keeps_data_and_logs_once(hass, caplog):
    client = _client([alert()])
    entry = await _setup(hass, client)
    client.get_firing_alerts.side_effect = McHarborPermissionError("secret detail")
    await _refresh(hass, entry)
    await _refresh(hass, entry)
    assert hass.states.get(SENSOR).state == "1"
    assert caplog.text.count("McHarborPermissionError") == 1
    assert "secret detail" not in caplog.text


async def test_instance_level_alert_fires_but_counts_nowhere(hass):
    events = async_capture_events(hass, EVENT_ALERT)
    client = _client()
    entry = await _setup(hass, client)
    client.get_firing_alerts.return_value = [alert("g1", env_id=None)]
    await _refresh(hass, entry)
    assert len(events) == 1
    assert events[0].data["environment"] is None
    assert "mcharbor_alert_g1" in async_get_persistent_notifications(hass)
    assert hass.states.get(SENSOR).state == "0"


async def test_notification_id_and_text_are_sanitized(hass):
    client = _client()
    entry = await _setup(hass, client)
    client.get_firing_alerts.return_value = [
        alert("x/../y z", name="[Evil](http://x)\nnew", msg="a" * 300)
    ]
    await _refresh(hass, entry)
    notes = async_get_persistent_notifications(hass)
    assert "mcharbor_alert_x_.._y_z" not in notes
    nid = "mcharbor_alert_x____y_z"
    assert nid in notes
    message = notes[nid]["message"]
    assert "[Evil](" not in message
    assert "a" * 101 not in message
