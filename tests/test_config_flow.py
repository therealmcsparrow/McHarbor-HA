"""Config, options, reauth and reconfigure flow tests."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mcharbor.api.errors import (
    McHarborAuthError,
    McHarborCertificateError,
    McHarborConnectionError,
)
from custom_components.mcharbor.api.models import About, Health, Permissions
from custom_components.mcharbor.const import (
    CONF_ALERT_NOTIFICATIONS,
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
    CONF_REMOVE_GONE_HOURS,
    CONF_STACKS,
    CONF_UNLOCK_APPROVE,
    CONF_UNLOCK_INSTALL,
    CONF_UPDATE_INTERVAL_HOURS,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.mcharbor.features import entity_features, scoped_permissions
from custom_components.mcharbor.filters import Selection, estimate
from tests._setup import container, make_client, make_entry, patched, result, stack

BASE = Path(__file__).parents[1] / "custom_components" / "mcharbor"

SECRET = "mch_SECRETKEY123"
USER_INPUT = {CONF_URL: "https://mch.lan", CONF_API_KEY: SECRET, CONF_VERIFY_SSL: True}

BROAD = Permissions(
    permissions=frozenset({"environments.view", "containers.view", "stacks.view", "events.view"}),
    wildcard=True,
)


async def _start(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _submit_user(hass, user_input=None):
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input or USER_INPUT
    )


def _entry(**kw):
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="inst-1",
        title="mch.lan",
        data={CONF_URL: "https://mch.lan", CONF_API_KEY: SECRET, CONF_VERIFY_SSL: True},
        options={
            CONF_ENVIRONMENTS: ["1"],
            CONF_UPDATE_INTERVAL_HOURS: 6,
            CONF_ALERT_NOTIFICATIONS: True,
        },
        **kw,
    )


async def test_user_flow_happy_path(hass, mock_client):
    result = await _submit_user(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "environments"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ENVIRONMENTS: ["1", "2"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "mch.lan"
    assert result["data"] == {
        CONF_URL: "https://mch.lan",
        CONF_API_KEY: SECRET,
        CONF_VERIFY_SSL: True,
    }
    assert result["options"] == {
        CONF_ENVIRONMENTS: ["1", "2"],
        CONF_UPDATE_INTERVAL_HOURS: 6,
        CONF_ALERT_NOTIFICATIONS: True,
    }
    assert result["result"].unique_id == "inst-1"


async def test_url_is_normalised_in_entry(hass, mock_client):
    result = await _submit_user(hass, {**USER_INPUT, CONF_URL: " https://mch.lan:8443/api/ "})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ENVIRONMENTS: ["1"]}
    )
    assert result["data"][CONF_URL] == "https://mch.lan:8443"
    assert result["title"] == "mch.lan"


@pytest.mark.parametrize(
    "url",
    ["mch.lan", "https://u:pw@mch.lan", "https://mch.lan?x=1", "https://mch.lan#f"],
)
async def test_user_step_bad_url(hass, mock_client, url):
    result = await _submit_user(hass, {**USER_INPUT, CONF_URL: url})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_url"}
    mock_client.cls.assert_not_called()


async def test_cannot_connect(hass, mock_client):
    mock_client.client.get_about.side_effect = McHarborConnectionError("x")
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_cannot_connect_logs_reason_without_key(hass, mock_client, caplog):
    mock_client.client.get_about.side_effect = McHarborConnectionError(
        f"text {SECRET}", reason="ClientConnectorError: Connection refused"
    )
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "cannot_connect"}
    assert "Connection refused" in caplog.text
    assert SECRET not in caplog.text


async def test_invalid_certificate(hass, mock_client):
    mock_client.client.get_about.side_effect = McHarborCertificateError("x")
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "invalid_certificate"}


async def test_invalid_auth(hass, mock_client):
    mock_client.client.get_permissions.side_effect = McHarborAuthError("x")
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "invalid_auth"}


async def test_unknown_error_logged_without_key(hass, mock_client, caplog):
    mock_client.client.get_about.side_effect = RuntimeError("boom")
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "unknown"}
    assert SECRET not in caplog.text


async def test_old_version_refused(hass, mock_client):
    mock_client.client.get_about.return_value = About(version="2026.10.4")
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "unsupported_version"}
    assert result["description_placeholders"]["version"] == "2026.10.4"
    assert result["description_placeholders"]["minimum"] == "2026.11.0"


async def test_missing_permissions_named(hass, mock_client):
    mock_client.client.get_permissions.return_value = Permissions(
        permissions=frozenset({"environments.view", "containers.view", "stacks.view"}),
        wildcard=False,
    )
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "missing_permissions"}
    assert "events.view" in result["description_placeholders"]["permissions"]


async def test_over_broad_key_refused_on_commercial(hass, mock_client):
    mock_client.client.get_permissions.return_value = BROAD
    mock_client.client.get_license_tier.return_value = "commercial"
    result = await _submit_user(hass)
    assert result["errors"] == {"base": "key_too_broad"}
    assert "containers.view" in result["description_placeholders"]["allowed"]


async def test_over_broad_key_allowed_on_homelab(hass, mock_client):
    mock_client.client.get_permissions.return_value = BROAD
    mock_client.client.get_license_tier.return_value = "homelab"
    result = await _submit_user(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "environments"


async def test_no_environments_aborts(hass, mock_client):
    mock_client.client.get_environments.return_value = []
    result = await _submit_user(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_environments"


async def test_duplicate_instance_aborts(hass, mock_client):
    _entry().add_to_hass(hass)
    result = await _submit_user(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_flow_updates_and_rejects_interval_below_1(hass, mock_client):
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "follow"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_ENVIRONMENTS: ["1", "2"]}
    )
    assert result["step_id"] == "features"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["step_id"] == "behaviour"

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {CONF_UPDATE_INTERVAL_HOURS: 0, CONF_ALERT_NOTIFICATIONS: True},
        )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_UPDATE_INTERVAL_HOURS: 12,
            CONF_ALERT_NOTIFICATIONS: False,
            CONF_REMOVE_GONE_HOURS: 30,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_ENVIRONMENTS: ["1", "2"],
        CONF_UPDATE_INTERVAL_HOURS: 12,
        CONF_ALERT_NOTIFICATIONS: False,
        CONF_REMOVE_GONE_HOURS: 30,
        CONF_STACKS: [],
        CONF_CONTAINERS: [],
        CONF_LABELS: [],
        CONF_FEATURES: {},
        CONF_ASSIST: "follow",
        CONF_NOTIFY_TARGETS: [],
        CONF_APPROVER_TARGETS: [],
        CONF_UNLOCK_APPROVE: True,
        CONF_UNLOCK_INSTALL: True,
        CONF_APPROVAL_IDENTITY: "basic",
        CONF_PHONE_MAP: {},
    }


# ---- the three-step options flow ------------------------------------------------------

FULL = Permissions(
    permissions=frozenset(
        {"environments.view", "containers.view", "stacks.view", "events.view", "host.view",
         "updates.view", "stacks.manage", "containers.manage", "account.self.manage",
         "alerts.view"}
    ),
    wildcard=False,
)
PIXEL = "notify.mobile_app_pixel"
IPHONE = "notify.mobile_app_iphone"


def _managed(name):
    return replace(stack(name), type="managed")


def _client():
    return make_client(
        stacks=[_managed("media"), _managed("other")],
        containers=[
            container("plex", stack="media"),
            container("redis", stack="other"),
            container("standalone", stack=None),
        ],
    )


@contextmanager
def _server(perms=FULL, client=None):
    """The integration and the options flow both see this server and this key."""
    with (
        patched(client or _client(), validation=result(perms=perms)) as handles,
        patch("custom_components.mcharbor.config_flow.validate_connection", handles.validate),
    ):
        yield handles


async def _loaded(hass, **options):
    entry = make_entry(**options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _phone_id(target):
    """The mobile_app entry id the tests give to the phone behind a notify target."""
    return "phone-" + target.removeprefix("notify.")


async def _notify_services(hass, *names):
    async def handler(call):
        return None

    for name in names:
        hass.services.async_register("notify", name, handler)
        MockConfigEntry(
            domain="mobile_app",
            entry_id=_phone_id(f"notify.{name}"),
            data={"device_name": name.removeprefix("mobile_app_"), "user_id": "u1"},
        ).add_to_hass(hass)


def _keys(form):
    return {str(key) for key in form["data_schema"].schema}


def _created(hass, entry):
    registry = er.async_get(hass)
    devices = {
        ident
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        for domain, ident in device.identifiers
        if domain == DOMAIN
    }
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    return len(devices) - 1, len(entities)  # minus the instance device


async def _configure(hass, flow, user_input):
    return await hass.config_entries.options.async_configure(flow["flow_id"], user_input)


async def _open_features(hass, entry, follow=None):
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["step_id"] == "follow"
    flow = await _configure(hass, flow, follow or {CONF_ENVIRONMENTS: ["1"]})
    assert flow["step_id"] == "features"
    return flow


async def _open_behaviour(hass, entry, features=None):
    flow = await _open_features(hass, entry)
    flow = await _configure(hass, flow, features or {})
    assert flow["step_id"] == "behaviour"
    return flow


async def test_options_three_steps_save_once(hass):
    with _server():
        entry = await _loaded(hass)
        before = dict(entry.options)
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        assert flow["step_id"] == "follow"
        flow = await _configure(
            hass, flow, {CONF_ENVIRONMENTS: ["1"], CONF_STACKS: ["media"], CONF_LABELS: ["a=b"]}
        )
        assert flow["step_id"] == "features"
        assert entry.options == before
        flow = await _configure(
            hass, flow, {"feature_host": False, "feature_notify_updates": True}
        )
        assert flow["step_id"] == "behaviour"
        assert entry.options == before
        flow = await _configure(hass, flow, {CONF_UPDATE_INTERVAL_HOURS: 12})
        assert flow["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert entry.options[CONF_STACKS] == ["media"]
        assert entry.options[CONF_LABELS] == ["a=b"]
        assert entry.options[CONF_FEATURES] == {"host": False, "notify_updates": True}
        assert entry.options[CONF_UPDATE_INTERVAL_HOURS] == 12
        assert entry.options[CONF_ENVIRONMENTS] == ["1"]


async def test_upgrade_empty_selection_keeps_all_devices(hass):
    with _server():
        entry = await _loaded(hass)  # options as 2026.12.8 wrote them: no new keys
        devices, entities = _created(hass, entry)
        assert devices and entities
        flow = await _open_behaviour(hass, entry)
        flow = await _configure(hass, flow, {})
        assert flow["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert Selection.from_options(entry.options).is_empty
        assert _created(hass, entry) == (devices, entities)


async def test_features_step_unavailable_has_no_toggle(hass):
    with _server():
        entry = await _loaded(hass)
        form = await _open_features(hass, entry)
        keys = _keys(form)
        status = form["description_placeholders"]["status"]
        assert "feature_alert_ack" not in keys
        assert "needs alerts.acknowledge" in status
        assert "feature_approve" not in keys
        assert "needs a service-account key" in status
        assert "feature_core" not in keys  # cannot be switched off
        assert {"feature_host", "feature_updates", "feature_stack_control"} <= keys


async def test_features_step_toggle_for_available_feature(hass):
    held = replace(
        FULL,
        permissions=FULL.permissions | {"alerts.acknowledge"},
        kind="service",
    )
    with _server(held):
        entry = await _loaded(hass)
        form = await _open_features(hass, entry)
        assert "feature_alert_ack" in _keys(form)
        flow = await _configure(hass, form, {"feature_alert_ack": True})
        flow = await _configure(hass, flow, {})
        assert flow["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_FEATURES] == {"alert_ack": True}


async def test_features_step_shows_counts(hass):
    with _server():
        entry = await _loaded(hass, **{CONF_STACKS: ["media"]})
        devices, entities = _created(hass, entry)
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        # Step 1 shows what is created now.
        assert flow["description_placeholders"]["devices"] == str(devices)
        assert flow["description_placeholders"]["entities"] == str(entities)
        # The user widens the selection to everything; step 2 counts the draft.
        flow = await _configure(hass, flow, {CONF_ENVIRONMENTS: ["1"], CONF_STACKS: []})
        shown = flow["description_placeholders"]
        enabled = entity_features(scoped_permissions(FULL, "1"), entry.options)
        expected = estimate(
            (c.data for c in entry.runtime_data.environments.values()), Selection(), enabled
        )
        assert shown["devices"] == str(expected.devices)
        assert shown["entities"] == str(expected.entities)
        flow = await _configure(hass, flow, {})
        flow = await _configure(hass, flow, {})
        assert flow["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert _created(hass, entry) == (int(shown["devices"]), int(shown["entities"]))
        assert _created(hass, entry)[1] > entities


def test_behaviour_assist_has_explanation():
    for name in ("strings.json", "translations/en.json"):
        strings = json.loads((BASE / name).read_text(encoding="utf-8"))
        behaviour = strings["options"]["step"]["behaviour"]
        text = behaviour["data_description"]["assist"]
        assert "voice" in text.lower()
        options = strings["selector"]["assist"]["options"]
        assert set(options) == {"follow", "hide_controls", "hide_all"}
        assert behaviour["data"]["assist"]


async def test_behaviour_step_defaults(hass):
    with _server():
        entry = await _loaded(hass)
        form = await _open_behaviour(hass, entry)
        keys = _keys(form)
        assert {
            CONF_UPDATE_INTERVAL_HOURS, CONF_ALERT_NOTIFICATIONS, CONF_REMOVE_GONE_HOURS,
            CONF_ASSIST, CONF_NOTIFY_TARGETS, CONF_APPROVER_TARGETS, CONF_UNLOCK_APPROVE,
            CONF_UNLOCK_INSTALL, CONF_APPROVAL_IDENTITY, CONF_PHONE_MAP,
        } <= keys
        flow = await _configure(hass, form, {})
        assert flow["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_UNLOCK_APPROVE] is True
        assert entry.options[CONF_UNLOCK_INSTALL] is True
        assert entry.options[CONF_ASSIST] == "follow"
        assert entry.options[CONF_APPROVAL_IDENTITY] == "basic"


async def test_on_behalf_hidden_without_capability(hass):
    with _server():
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel")
        form = await _open_behaviour(hass, entry)
        with pytest.raises(InvalidData):
            await _configure(
                hass,
                form,
                {
                    CONF_APPROVAL_IDENTITY: "on_behalf",
                    CONF_NOTIFY_TARGETS: [PIXEL],
                    CONF_APPROVER_TARGETS: [PIXEL],
                    CONF_PHONE_MAP: [f"{PIXEL}=alice"],
                },
            )
        flow = await _configure(hass, form, {CONF_APPROVAL_IDENTITY: "phone_map",
                                             CONF_NOTIFY_TARGETS: [PIXEL],
                                             CONF_APPROVER_TARGETS: [PIXEL],
                                             CONF_PHONE_MAP: [f"{PIXEL}=alice"]})
        assert flow["type"] is FlowResultType.CREATE_ENTRY


async def test_on_behalf_offered_with_capability(hass):
    capable = replace(FULL, features=frozenset({"approvals.on_behalf"}))
    with _server(capable):
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel")
        form = await _open_behaviour(hass, entry)
        flow = await _configure(
            hass,
            form,
            {
                CONF_APPROVAL_IDENTITY: "on_behalf",
                CONF_NOTIFY_TARGETS: [PIXEL],
                CONF_APPROVER_TARGETS: [PIXEL],
                CONF_PHONE_MAP: [f"{PIXEL}=alice"],
            },
        )
        assert flow["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_APPROVAL_IDENTITY] == "on_behalf"
        assert entry.options[CONF_PHONE_MAP] == {_phone_id(PIXEL): "alice"}


async def test_on_behalf_submit_without_capability_is_refused(hass):
    """The selector hides on_behalf, but a hand-built submit must be refused by the step."""
    with _server():
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel")
        form = await _open_behaviour(hass, entry)
        handler = hass.config_entries.options._progress[form["flow_id"]]
        before = dict(entry.options)
        shown = await handler.async_step_behaviour(
            {
                CONF_APPROVAL_IDENTITY: "on_behalf",
                CONF_NOTIFY_TARGETS: [PIXEL],
                CONF_APPROVER_TARGETS: [PIXEL],
                CONF_PHONE_MAP: [f"{PIXEL}=alice"],
            }
        )
        assert shown["type"] is FlowResultType.FORM
        assert shown["errors"] == {CONF_APPROVAL_IDENTITY: "on_behalf_unsupported"}
        assert entry.options == before


async def test_phone_map_duplicate_target_is_an_error(hass):
    with _server():
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel", "mobile_app_iphone")
        form = await _open_behaviour(hass, entry)
        base = {
            CONF_APPROVAL_IDENTITY: "phone_map",
            CONF_NOTIFY_TARGETS: [PIXEL, IPHONE],
            CONF_APPROVER_TARGETS: [PIXEL, IPHONE],
        }
        bad = await _configure(
            hass,
            form,
            {**base, CONF_PHONE_MAP: [f"{PIXEL}=alice", f"{IPHONE}=bob", f"{PIXEL}=carol"]},
        )
        assert bad["type"] is FlowResultType.FORM
        assert bad["errors"] == {CONF_PHONE_MAP: "duplicate_phone_map"}
        assert CONF_PHONE_MAP not in entry.options or entry.options[CONF_PHONE_MAP] == {}
        good = await _configure(
            hass, form, {**base, CONF_PHONE_MAP: [f"{PIXEL}=alice", f"{IPHONE}=bob"]}
        )
        assert good["type"] is FlowResultType.CREATE_ENTRY


async def test_features_status_words_come_from_translations(hass):
    async def fake(hass_, language, category, integrations=None, config_flow=None):
        assert language == hass.config.language
        assert list(integrations) == [DOMAIN]
        return {
            f"component.{DOMAIN}.options.step.features.data.feature_host": "HOST-LABEL",
            f"component.{DOMAIN}.options.step.features.data.feature_approve": "APPROVE-LABEL",
            f"component.{DOMAIN}.selector.feature_status.options.off": "OFF-WORD",
            f"component.{DOMAIN}.selector.feature_status.options.needs_service_account": (
                "SERVICE-WORD"
            ),
        }

    with _server():
        entry = await _loaded(hass, **{CONF_FEATURES: {"host": False}})
        with patch("custom_components.mcharbor.config_flow.async_get_translations", fake):
            form = await _open_features(hass, entry)
    status = form["description_placeholders"]["status"]
    assert "- HOST-LABEL: OFF-WORD" in status
    assert "- APPROVE-LABEL: SERVICE-WORD" in status


async def test_features_status_english_from_strings(hass):
    with _server():
        entry = await _loaded(hass, **{CONF_FEATURES: {"host": False}})
        form = await _open_features(hass, entry)
    lines = form["description_placeholders"]["status"].splitlines()
    assert "- Host sensors: Off" in lines
    assert "- Update entities: On" in lines
    assert "- Acknowledge alerts: Unavailable: needs alerts.acknowledge" in lines


async def test_features_status_says_one_of_when_either_permission_is_enough(hass):
    perms = replace(FULL, permissions=FULL.permissions - {"account.self.manage"})
    with _server(perms):
        entry = await _loaded(hass)
        form = await _open_features(hass, entry)
    lines = form["description_placeholders"]["status"].splitlines()
    assert (
        "- Follow-through on held actions: "
        "Unavailable: needs one of account.self.manage, approvals.run"
    ) in lines


@pytest.mark.parametrize("identity", ["phone_map", "on_behalf"])
async def test_phone_map_required_for_phone_map_and_on_behalf(hass, identity):
    capable = replace(FULL, features=frozenset({"approvals.on_behalf"}))
    with _server(capable):
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel", "mobile_app_iphone")
        form = await _open_behaviour(hass, entry)
        base = {
            CONF_APPROVAL_IDENTITY: identity,
            CONF_NOTIFY_TARGETS: [PIXEL, IPHONE],
            CONF_APPROVER_TARGETS: [PIXEL, IPHONE],
        }
        # No map at all.
        bad = await _configure(hass, form, base)
        assert bad["type"] is FlowResultType.FORM
        assert bad["errors"] == {CONF_PHONE_MAP: "phone_map_required"}
        # One approver phone without a user.
        bad = await _configure(hass, form, {**base, CONF_PHONE_MAP: [f"{PIXEL}=alice"]})
        assert bad["errors"] == {CONF_PHONE_MAP: "phone_map_required"}
        # A line that is not "target=user".
        bad = await _configure(hass, form, {**base, CONF_PHONE_MAP: [PIXEL, f"{IPHONE}=bob"]})
        assert bad["errors"] == {CONF_PHONE_MAP: "invalid_phone_map"}
        good = await _configure(
            hass, form, {**base, CONF_PHONE_MAP: [f"{PIXEL}=alice", f"{IPHONE}=bob"]}
        )
        assert good["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_PHONE_MAP] == {
            _phone_id(PIXEL): "alice",
            _phone_id(IPHONE): "bob",
        }
        # The form shows the friendly notify names again, not the stored ids.
        again = await _open_behaviour(hass, entry)
        shown = next(k for k in again["data_schema"].schema if k == CONF_PHONE_MAP)
        assert shown.default() == [f"{PIXEL}=alice", f"{IPHONE}=bob"]


async def test_phone_map_refuses_an_unknown_phone_or_a_shared_name(hass):
    with _server():
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel")
        form = await _open_behaviour(hass, entry)
        base = {
            CONF_APPROVAL_IDENTITY: "phone_map",
            CONF_NOTIFY_TARGETS: [PIXEL],
            CONF_APPROVER_TARGETS: [PIXEL],
        }
        # A phone Home Assistant does not know.
        unknown = [f"{PIXEL}=alice", "notify.mobile_app_x=bob"]
        bad = await _configure(hass, form, {**base, CONF_PHONE_MAP: unknown})
        assert bad["errors"] == {CONF_PHONE_MAP: "unknown_phone"}
        # Two phones with the same notify name: the name says nothing about who it is.
        MockConfigEntry(
            domain="mobile_app",
            entry_id="phone-twin",
            data={"device_name": "Pixel", "user_id": "u2"},
        ).add_to_hass(hass)
        bad = await _configure(hass, form, {**base, CONF_PHONE_MAP: [f"{PIXEL}=alice"]})
        assert bad["errors"] == {CONF_PHONE_MAP: "unknown_phone"}
        assert CONF_PHONE_MAP not in entry.options or entry.options[CONF_PHONE_MAP] == {}


async def test_basic_identity_needs_no_phone_map(hass):
    with _server():
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel")
        form = await _open_behaviour(hass, entry)
        flow = await _configure(
            hass, form, {CONF_NOTIFY_TARGETS: [PIXEL], CONF_APPROVER_TARGETS: [PIXEL]}
        )
        assert flow["type"] is FlowResultType.CREATE_ENTRY


async def test_approver_targets_must_be_notify_targets(hass):
    with _server():
        entry = await _loaded(hass)
        await _notify_services(hass, "mobile_app_pixel", "mobile_app_iphone")
        form = await _open_behaviour(hass, entry)
        bad = await _configure(
            hass, form, {CONF_NOTIFY_TARGETS: [PIXEL], CONF_APPROVER_TARGETS: [IPHONE]}
        )
        assert bad["errors"] == {CONF_APPROVER_TARGETS: "approvers_not_in_targets"}


async def test_labels_must_be_key_value(hass):
    with _server():
        entry = await _loaded(hass)
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        bad = await _configure(hass, flow, {CONF_ENVIRONMENTS: ["1"], CONF_LABELS: ["nokey"]})
        assert bad["step_id"] == "follow"
        assert bad["errors"] == {CONF_LABELS: "invalid_label"}
        bad = await _configure(hass, flow, {CONF_ENVIRONMENTS: []})
        assert bad["errors"] == {"base": "no_environments_selected"}


async def test_reauth_updates_key(hass, mock_client):
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "mch_NEWKEY"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == "mch_NEWKEY"
    assert entry.data[CONF_URL] == "https://mch.lan"
    # The reload that reauth starts must end before teardown (no lingering store timer).
    await hass.async_block_till_done()


async def test_reauth_bad_key_shows_error(hass, mock_client):
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    mock_client.client.get_permissions.side_effect = McHarborAuthError("x")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "bad"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_API_KEY] == SECRET


async def test_reauth_other_instance_aborts(hass, mock_client):
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    mock_client.client.get_health.return_value = Health(instance_id="inst-2")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "mch_NEWKEY"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_instance"
    assert entry.data[CONF_API_KEY] == SECRET


async def test_reconfigure_changes_url(hass, mock_client):
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: "https://new.lan:8443/", CONF_VERIFY_SSL: False},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_URL] == "https://new.lan:8443"
    assert entry.data[CONF_VERIFY_SSL] is False
    assert entry.data[CONF_API_KEY] == SECRET
    # The reload that reconfigure starts must end before teardown (no lingering store timer).
    await hass.async_block_till_done()


async def test_reconfigure_other_instance_aborts(hass, mock_client):
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    mock_client.client.get_health.return_value = Health(instance_id="inst-2")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "https://new.lan", CONF_VERIFY_SSL: True}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_instance"
    assert entry.data[CONF_URL] == "https://mch.lan"
