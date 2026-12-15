"""Config, options, reauth and reconfigure flow tests."""

from __future__ import annotations

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType, InvalidData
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
    CONF_ENVIRONMENTS,
    CONF_REMOVE_GONE_HOURS,
    CONF_UPDATE_INTERVAL_HOURS,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
)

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
    assert result["step_id"] == "init"

    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_ENVIRONMENTS: ["1"],
                CONF_UPDATE_INTERVAL_HOURS: 0,
                CONF_ALERT_NOTIFICATIONS: True,
            },
        )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENVIRONMENTS: ["1", "2"],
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
    }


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
