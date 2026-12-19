"""Key-leak, fail-closed and placeholder-cap tests for the config flow."""

from __future__ import annotations

import logging

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import TextSelector, TextSelectorType

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborAuthError,
    McHarborConnectionError,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import About, Permissions
from custom_components.mcharbor.const import (
    CONF_API_KEY,
    CONF_URL,
    CONF_VERIFY_SSL,
    USER_AGENT,
)

from .test_config_flow import BROAD, _entry, _submit_user

KEY = "SECRET-KEY-123"
INPUT = {CONF_URL: "https://mch.lan", CONF_API_KEY: KEY, CONF_VERIFY_SSL: True}

NO_EVENTS = Permissions(
    permissions=frozenset({"environments.view", "containers.view", "stacks.view"}),
    wildcard=False,
)


def _assert_clean(result, caplog):
    assert KEY not in caplog.text
    assert KEY not in repr(result.get("errors"))
    assert KEY not in repr(result.get("description_placeholders"))


@pytest.mark.parametrize(
    ("method", "exc", "reason"),
    [
        ("get_about", McHarborConnectionError(f"cannot connect {KEY}"), "cannot_connect"),
        ("get_about", McHarborApiError(f"HTTP 500 {KEY}", 500), "cannot_connect"),
        ("get_permissions", McHarborAuthError(f"bad key {KEY}"), "invalid_auth"),
        (
            "get_permissions",
            McHarborPermissionError(f"denied {KEY}", permission="events.view"),
            "missing_permissions",
        ),
        ("get_environments", McHarborPermissionError(f"denied {KEY}"), "missing_permissions"),
        ("get_about", RuntimeError("boom"), "unknown"),
    ],
)
async def test_error_paths_never_leak_key(hass, mock_client, caplog, method, exc, reason):
    caplog.set_level(logging.DEBUG)
    getattr(mock_client.client, method).side_effect = exc
    result = await _submit_user(hass, INPUT)
    assert result["errors"] == {"base": reason}
    _assert_clean(result, caplog)


async def test_unsupported_version_never_leaks_key(hass, mock_client, caplog):
    caplog.set_level(logging.DEBUG)
    mock_client.client.get_about.return_value = About(version="2026.10.4")
    result = await _submit_user(hass, INPUT)
    assert result["errors"] == {"base": "unsupported_version"}
    _assert_clean(result, caplog)


async def test_missing_permissions_never_leaks_key(hass, mock_client, caplog):
    caplog.set_level(logging.DEBUG)
    mock_client.client.get_permissions.return_value = NO_EVENTS
    result = await _submit_user(hass, INPUT)
    assert result["errors"] == {"base": "missing_permissions"}
    _assert_clean(result, caplog)


async def test_key_too_broad_never_leaks_key(hass, mock_client, caplog):
    caplog.set_level(logging.DEBUG)
    mock_client.client.get_permissions.return_value = BROAD
    result = await _submit_user(hass, INPUT)
    assert result["errors"] == {"base": "key_too_broad"}
    _assert_clean(result, caplog)


async def test_options_fallback_never_leaks_key(hass, mock_client, caplog):
    caplog.set_level(logging.DEBUG)
    entry = _entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_API_KEY: KEY})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    mock_client.client.get_about.side_effect = McHarborConnectionError(f"cannot {KEY}")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "follow"
    assert KEY not in caplog.text
    assert KEY not in repr(result.get("errors"))


async def test_reauth_failure_never_leaks_key(hass, mock_client, caplog):
    caplog.set_level(logging.DEBUG)
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    mock_client.client.get_permissions.side_effect = McHarborAuthError(f"bad {KEY}")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: KEY}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    _assert_clean(result, caplog)


# ---- fail-closed on an unreadable tier -------------------------------------


async def test_tier_error_with_broad_key_is_refused(hass, mock_client):
    mock_client.client.get_permissions.return_value = BROAD
    mock_client.client.get_license_tier.side_effect = McHarborApiError("HTTP 500", 500)
    result = await _submit_user(hass, INPUT)
    assert result["errors"] == {"base": "key_too_broad"}


async def test_tier_error_with_narrow_key_proceeds(hass, mock_client):
    mock_client.client.get_license_tier.side_effect = McHarborConnectionError("down")
    result = await _submit_user(hass, INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "environments"


# ---- placeholder cap, user agent ---------------------------------------------


async def test_server_text_in_placeholders_is_capped(hass, mock_client):
    mock_client.client.get_about.return_value = About(version="2026.1." + "9" * 500)
    result = await _submit_user(hass, INPUT)
    assert result["errors"] == {"base": "unsupported_version"}
    assert len(result["description_placeholders"]["version"]) <= 200


async def test_permission_names_in_placeholders_are_capped(hass, mock_client):
    mock_client.client.get_permissions.side_effect = McHarborPermissionError(
        "denied", permission="x." + "p" * 500
    )
    result = await _submit_user(hass, INPUT)
    assert result["errors"] == {"base": "missing_permissions"}
    assert len(result["description_placeholders"]["permissions"]) <= 200


async def test_flow_builds_client_with_versioned_user_agent(hass, mock_client):
    await _submit_user(hass, INPUT)
    assert mock_client.cls.call_args.kwargs["user_agent"] == USER_AGENT
    assert USER_AGENT.startswith("HomeAssistant-McHarbor/")
    assert USER_AGENT.split("/", 1)[1][0].isdigit()


# ---- API key input must be masked ---------------------------------------------


def _api_key_validator(result):
    for marker, validator in result["data_schema"].schema.items():
        if marker == CONF_API_KEY:
            return validator
    raise AssertionError("CONF_API_KEY not in schema")


def _assert_password_selector(validator):
    assert isinstance(validator, TextSelector)
    assert validator.config["type"] == TextSelectorType.PASSWORD


async def test_user_step_api_key_is_masked(hass, mock_client):
    result = await hass.config_entries.flow.async_init(
        "mcharbor", context={"source": "user"}
    )
    assert result["step_id"] == "user"
    _assert_password_selector(_api_key_validator(result))


async def test_reauth_step_api_key_is_masked(hass, mock_client):
    entry = _entry()
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    _assert_password_selector(_api_key_validator(result))
