"""Tests for diagnostics, redaction and the log-once rule."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from datetime import timedelta

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.mcharbor.api.errors import (
    McHarborApprovalRequired,
    McHarborConnectionError,
)
from custom_components.mcharbor.api.models import AlertEvent
from custom_components.mcharbor.const import (
    ASSIST_HIDE_CONTROLS,
    CONF_API_KEY,
    CONF_APPROVAL_IDENTITY,
    CONF_APPROVER_TARGETS,
    CONF_ASSIST,
    CONF_CONTAINERS,
    CONF_ENVIRONMENTS,
    CONF_FEATURES,
    CONF_LABELS,
    CONF_NOTIFY_TARGETS,
    CONF_PHONE_MAP,
    CONF_STACKS,
    CONF_UNLOCK_APPROVE,
    CONF_UNLOCK_INSTALL,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
    IDENTITY_PHONE_MAP,
)
from custom_components.mcharbor.diagnostics import (
    REDACTED,
    async_get_config_entry_diagnostics,
    redact_strings,
)
from custom_components.mcharbor.features import FEATURES
from custom_components.mcharbor.live import EventListener
from tests._setup import IID, NARROW, make_client, result, setup
from tests.test_approvals import MANAGE, _approval, _hold
from tests.test_live import BLOCK, CONNECTED, Harness
from tests.test_services import PERMS as SERVICE_PERMS

KEY = "mch_secret"
PERMS = replace(MANAGE, permissions=MANAGE.permissions | {"alerts.view"})
LIVE_LOGGER = "custom_components.mcharbor.live"
COORD_LOGGER = "custom_components.mcharbor.coordinator"


def _entry(extra_data=None, extra_options=None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=IID,
        title="mcharbor.homelab.example",
        data={
            CONF_URL: "https://10.0.0.5",
            CONF_API_KEY: KEY,
            CONF_VERIFY_SSL: True,
            **(extra_data or {}),
        },
        options={CONF_ENVIRONMENTS: ["1"], **(extra_options or {})},
    )


def _alert() -> AlertEvent:
    return AlertEvent(
        id="a1",
        alert_id="rule-1",
        alert_name="High CPU",
        environment_id="1",
        subject_name="plex",
        state="firing",
        severity="critical",
        message="CPU 99%",
        created_at="2026-12-05T10:00:00Z",
    )


async def _diag(hass, entry, client, perms=NARROW, version="2026.11.2"):
    await setup(hass, entry, client, validation=replace(result(perms=perms), version=version))
    return await async_get_config_entry_diagnostics(hass, entry)


async def test_diagnostics_redacts_key_url_and_ips(hass):
    entry = _entry(
        extra_data={
            "note": "https://user:pw@10.0.0.5",
            "hosts": ["fe80::1", "192.168.1.10", {"deep": "reach 192.168.1.10:8080 now"}],
        },
        extra_options={"since": "2026-12-05T10:00:00Z"},
    )
    diag = await _diag(hass, entry, make_client(), version="0.14.2")
    text = json.dumps(diag)
    for leaked in (KEY, "https://user:pw@10.0.0.5", "pw@", "fe80::1", "192.168.1.10", "10.0.0.5"):
        assert leaked not in text
    assert REDACTED in text
    assert diag["entry"]["data"][CONF_API_KEY] == REDACTED
    assert diag["entry"]["data"][CONF_URL] == REDACTED
    # versions and timestamps are not mangled
    assert diag["mcharbor"]["version"] == "0.14.2"
    assert diag["entry"]["options"]["since"] == "2026-12-05T10:00:00Z"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.14.2", "0.14.2"),
        ("2026.11.2", "2026.11.2"),
        ("10:00:00", "10:00:00"),
        ("2026-12-05T10:00:00+01:00", "2026-12-05T10:00:00+01:00"),
        ("http://user:pw@host.example/x", "http://host.example/x"),
        ("see 10.0.0.5.", f"see {REDACTED}."),
        ("10.0.0.5:8080", f"{REDACTED}:8080"),
        ("[fe80::1]:80", f"[{REDACTED}]:80"),
        ("::ffff:10.0.0.5", REDACTED),
        ("999.1.1.1", "999.1.1.1"),
    ],
)
def test_redact_strings(value, expected):
    assert redact_strings(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # R-1: an address after "word:" used to survive
        ("host:10.0.0.5", f"host:{REDACTED}"),
        ("ip:192.168.1.10", f"ip:{REDACTED}"),
        ("addr:10.0.0.5", f"addr:{REDACTED}"),
        ("cafe:10.0.0.5", f"cafe:{REDACTED}"),
        ("host:10.0.0.5:8080", f"host:{REDACTED}:8080"),
        ("ip=10.0.0.5, port 80", f"ip={REDACTED}, port 80"),
        # M5-L1: leading zeros, hex parts, IPv6 forms
        ("010.000.000.001", REDACTED),
        ("192.168.001.010", REDACTED),
        ("0x7f.0.0.1", REDACTED),
        ("fe80::1", REDACTED),
        ("host:fe80::1", f"host:{REDACTED}"),
        ("2001:db8:0:0:0:0:0:1", REDACTED),
        ("::1", REDACTED),
        ("::ffff:010.0.0.5", REDACTED),
        ("1:2:3:4:5:6:7:8:80", f"{REDACTED}:80"),
        # I-2: an IPv4 that ends a colon chain of hex-only groups
        ("a:b:10.0.0.5", f"a:b:{REDACTED}"),
        ("dead:beef:10.0.0.5", f"dead:beef:{REDACTED}"),
        ("12:30:10.0.0.5", f"12:30:{REDACTED}"),
        ("abc:def:192.168.1.1", f"abc:def:{REDACTED}"),
        ("1:2:3:4:5:6:7:8:10.0.0.5", f"{REDACTED}:{REDACTED}"),
        ("seen a:b:10.0.0.5 twice", f"seen a:b:{REDACTED} twice"),
        ("a:b:2026.11.0", "a:b:2026.11.0"),
        ("12:30:0.14.2", "12:30:0.14.2"),
        # credentials end at the last "@" of the authority
        ("https://u:p@ss@host", "https://host"),
        ("https://u:p@ss@host/x", "https://host/x"),
        ("https://admin:s3cr@t!@10.0.0.5:8443", f"https://{REDACTED}:8443"),
        ("https://u:pa:ss@h/a@b", "https://h/a@b"),
        # versions and look-alikes survive
        ("0.14.2", "0.14.2"),
        ("2026.11.0", "2026.11.0"),
        ("version 2026.12.1 (build 0.14.2)", "version 2026.12.1 (build 0.14.2)"),
        ("1.2.3.4.5", "1.2.3.4.5"),
        ("2026.11.0.1", "2026.11.0.1"),
        ("256.1.1.1", "256.1.1.1"),
        ("a:b", "a:b"),
    ],
)
def test_redact_strings_bypasses_and_versions(value, expected):
    assert redact_strings(value) == expected


def test_redact_walks_dict_keys():
    from custom_components.mcharbor.diagnostics import _walk

    out = _walk({"10.0.0.5": {"https://u:p@ss@h": 1}, "ok": ["host:10.0.0.5"], 7: "x"})
    assert out == {REDACTED: {"https://h": 1}, "ok": [f"host:{REDACTED}"], 7: "x"}


_HOSTILE = [
    "2026.12.1 " + "a" * 200_000,
    "a" * 200_000,
    ":" * 200_000,
    "a:" * 100_000,
    "1." * 100_000,
    "1.1." * 50_000,
    "0x" * 100_000,
    "::ffff:" * 30_000,
    "a://" * 50_000,
    "https://" + "@" * 200_000,
    "https://" + "a" * 200_000,
    "https://" + ":@" * 100_000,
    "https://" + "a:" * 100_000 + "@",
    "1:2:3:4:5:6:7:" * 15_000,
    "http://" * 30_000,
]


@pytest.mark.parametrize("text", _HOSTILE, ids=[f"hostile{i}" for i in range(len(_HOSTILE))])
def test_redact_strings_is_linear_on_hostile_input(text):
    import time

    assert len(text) >= 200_000
    # The slowest input takes about 0.3 s alone and grows linearly, but a full suite on a
    # busy machine slows it four times or more. A quadratic scan of 200,000 characters
    # takes minutes, so 5 s still catches it. Best of three absorbs a single slow run.
    limit = 5.0
    timings = []
    for _ in range(3):
        started = time.monotonic()
        redact_strings(text)
        timings.append(time.monotonic() - started)
        if timings[-1] < limit:
            break
    assert min(timings) < limit, timings


async def test_diagnostics_shows_counts_and_flags_only(hass):
    client = make_client()
    client.get_firing_alerts.return_value = [_alert()]
    entry = _entry()
    diag = await _diag(hass, entry, client, perms=PERMS)
    mch = diag["mcharbor"]
    assert mch["permissions"] == sorted(PERMS.permissions)
    assert mch["tier"] == "homelab"
    assert mch["verdict"] == "ok"
    env = mch["environments"]["1"]
    assert env == {
        "connected": True,
        "stream_connected": False,
        "containers": 2,
        "stacks": 1,
        "last_update_success": True,
    }
    assert mch["alerts"] == {"present": True, "last_update_success": True, "firing": 1}
    assert mch["approvals"] == {"tracked": 0}
    text = json.dumps(diag)
    for private in ("plex", "media", "standalone", "Local", "mcharbor.homelab.example", IID):
        assert private not in text
    assert "title" not in diag["entry"]


async def test_diagnostics_feature_states_redacted(hass):
    """The states and settings of this release are in diagnostics; people and secrets are not."""
    person = "carlo.hermus"
    phone = "notify.mobile_app_carlos_iphone"
    phone_entry = "01JABCPHONEENTRYID"
    entry = _entry(
        extra_options={
            CONF_FEATURES: {
                "approve": True,
                "alert_ack": True,
                "notify_approvals": True,
                "notify_alerts": True,
            },
            CONF_NOTIFY_TARGETS: [phone, "notify.mobile_app_kitchen_tablet"],
            CONF_APPROVER_TARGETS: [phone],
            CONF_PHONE_MAP: {phone_entry: person},
            CONF_APPROVAL_IDENTITY: IDENTITY_PHONE_MAP,
            CONF_UNLOCK_APPROVE: False,
            CONF_UNLOCK_INSTALL: True,
            CONF_ASSIST: ASSIST_HIDE_CONTROLS,
            CONF_STACKS: ["media"],
            CONF_CONTAINERS: ["plex"],
            CONF_LABELS: ["owner=carlo"],
        }
    )
    client = make_client()
    client.get_firing_alerts.return_value = []
    diag = await _diag(hass, entry, client, perms=SERVICE_PERMS)

    # The token store is never dumped: a minted token is not in the output, only a count.
    token = entry.runtime_data.notify.tokens.mint(
        "APPROVE",
        entry.entry_id,
        "appr-1",
        "mcharbor_approval_appr-1",
        frozenset({"user-1"}),
        dt_util.utcnow() + timedelta(hours=1),
        device=phone,
        label="media",
        phone_entry_id=phone_entry,
    )
    diag = await async_get_config_entry_diagnostics(hass, entry)

    mch = diag["mcharbor"]
    assert set(mch["features"]) == {f.key for f in FEATURES}
    assert mch["features"]["core"] == "on"
    assert mch["features"]["approve"] == "on"
    assert mch["features"]["alert_ack"] == "on"
    assert mch["features"]["notify_approvals"] == "on"
    assert mch["features"]["notify_alerts"] == "on"
    assert mch["features"]["notify_updates"] == "off_by_user"
    assert mch["features"]["backups"] == "missing"
    assert mch["settings"] == {
        "kind": "service",
        "approval_identity": "phone_map",
        "on_behalf_supported": True,
        "assist": "hide_controls",
        "unlock_approve": False,
        "unlock_install": True,
        "notify_targets": 2,
        "approver_targets": 1,
        "phone_map": 1,
        "open_buttons": 1,
    }
    options = diag["entry"]["options"]
    assert options[CONF_APPROVAL_IDENTITY] == "phone_map"
    assert options[CONF_ASSIST] == "hide_controls"
    assert options[CONF_UNLOCK_APPROVE] is False
    assert options[CONF_FEATURES]["approve"] is True
    for key in (
        CONF_API_KEY,
        CONF_PHONE_MAP,
        CONF_NOTIFY_TARGETS,
        CONF_APPROVER_TARGETS,
        CONF_STACKS,
        CONF_CONTAINERS,
        CONF_LABELS,
    ):
        assert diag["entry"]["data"].get(key, options.get(key)) == REDACTED, key

    text = json.dumps(diag)
    for private in (
        KEY,
        token,
        "MCHARBOR_",
        person,
        phone,
        "carlos_iphone",
        "kitchen_tablet",
        phone_entry,
        "owner=carlo",
        "plex",
        "media",
    ):
        assert private not in text, private


async def test_diagnostics_without_alerts_permission(hass):
    diag = await _diag(hass, _entry(), make_client())
    assert diag["mcharbor"]["alerts"] == {
        "present": False,
        "last_update_success": None,
        "firing": 0,
    }


async def test_unavailable_logged_once(hass, caplog):
    caplog.set_level(logging.DEBUG)
    entry = _entry()
    client = make_client()
    await setup(hass, entry, client, validation=result())
    coordinator = entry.runtime_data.environments["1"]

    def loud(logger):
        return [
            r
            for r in caplog.records
            if r.name == logger and r.levelno >= logging.INFO
        ]

    caplog.clear()
    # coordinator: repeated failures log once, recovery once
    client.get_containers.side_effect = McHarborConnectionError("down")
    for _ in range(4):
        await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert len(loud(COORD_LOGGER)) == 1
    assert "McHarborConnectionError" in loud(COORD_LOGGER)[0].getMessage()
    client.get_containers.side_effect = None
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    recovered = loud(COORD_LOGGER)
    assert len(recovered) == 2
    assert "recovered" in recovered[1].getMessage()

    # stacks failing while the rest works: once at warning, then debug
    caplog.clear()
    client.get_stacks.side_effect = McHarborConnectionError("down")
    for _ in range(3):
        await coordinator.async_refresh()
    assert len(loud(COORD_LOGGER)) == 1


async def test_stream_unavailable_and_restored_logged_once(hass, caplog):
    err = McHarborConnectionError("down")
    h = Harness(hass, [[CONNECTED, err], [err], [err], [err], [CONNECTED, BLOCK]])
    with caplog.at_level(logging.DEBUG, logger=LIVE_LOGGER):
        h.listener.start()
        await h.settle(100)
    loud = [r for r in caplog.records if r.name == LIVE_LOGGER and r.levelno >= logging.INFO]
    assert [(r.levelno, r.getMessage()) for r in loud] == [
        (logging.INFO, "Environment 1 stream unavailable"),
        (logging.INFO, "Environment 1 stream restored"),
    ]
    debug = [r for r in caplog.records if r.levelno == logging.DEBUG and r.name == LIVE_LOGGER]
    assert any("McHarborConnectionError" in r.getMessage() for r in debug)
    await h.listener.stop()


async def test_stream_never_connected_logs_nothing_above_debug(hass, caplog):
    err = McHarborConnectionError("down")
    h = Harness(hass, [[err], [err], [err]])
    with caplog.at_level(logging.DEBUG, logger=LIVE_LOGGER):
        h.listener.start()
        await h.settle(100)
    # Only the integration's own loggers count: asyncio's slow-callback warnings
    # ("Executing ... took ...") appear under load and say nothing about the integration.
    own = [r for r in caplog.records if r.name.startswith("custom_components.mcharbor")]
    assert [r for r in own if r.levelno >= logging.INFO] == []
    await h.listener.stop()


async def test_key_not_in_logs(hass, freezer, caplog):
    caplog.set_level(logging.DEBUG)
    client = make_client()
    client.get_my_approvals.return_value = []
    client.get_approval.return_value = _approval("pending")
    client.get_firing_alerts.return_value = []
    entry = _entry()
    await setup(hass, entry, client, validation=result(perms=PERMS))
    data = entry.runtime_data

    # a failed action
    client.stack_action.side_effect = McHarborConnectionError(f"{KEY} refused")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": "switch.media_running"}, blocking=True
        )
    await hass.async_block_till_done()

    # an SSE error (a real listener on the real coordinator)
    def broken_stream(env_id):
        async def gen():
            raise McHarborConnectionError(f"{KEY} stream")
            yield

        return gen()

    client.stream_events = broken_stream
    listener = EventListener(hass, client, data.environments["1"])
    listener._sleep = lambda delay: asyncio.sleep(0)
    listener.start()
    for _ in range(20):
        await asyncio.sleep(0)
    await listener.stop()

    # an approval poll error
    client.stack_action.side_effect = McHarborApprovalRequired(_hold())
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.media_running"}, blocking=True
    )
    await hass.async_block_till_done()
    client.get_approval.side_effect = McHarborConnectionError(f"{KEY} poll")
    for _ in range(2):
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    # an alerts error
    client.get_firing_alerts.side_effect = McHarborConnectionError(f"{KEY} alerts")
    await data.alerts.async_refresh()
    await hass.async_block_till_done()

    assert "McHarborConnectionError" in caplog.text
    assert KEY not in caplog.text
