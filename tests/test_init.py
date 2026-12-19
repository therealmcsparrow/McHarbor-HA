"""Tests for entry setup, the device tree and unload."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir

from custom_components.mcharbor import async_remove_config_entry_device
from custom_components.mcharbor.api.models import Permissions
from custom_components.mcharbor.config_flow import (
    CannotConnect,
    InvalidAuth,
    KeyTooBroad,
    MissingPermissions,
    UnsupportedVersion,
)
from custom_components.mcharbor.const import DOMAIN
from custom_components.mcharbor.policy import Verdict
from tests._setup import (
    API_KEY,
    IID,
    NARROW,
    env,
    make_client,
    make_entry,
    patched,
    result,
    setup,
)


def _device(hass, entry, ident):
    return dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ident), entry.entry_id)


async def test_setup_creates_device_tree(hass):
    entry = make_entry()
    await setup(hass, entry, make_client())
    assert entry.state is ConfigEntryState.LOADED

    instance = _device(hass, entry, IID)
    environment = _device(hass, entry, f"{IID}_1")
    stack = _device(hass, entry, f"{IID}_stack_media")
    plex = _device(hass, entry, f"{IID}_1_container_plex")
    solo = _device(hass, entry, f"{IID}_1_container_standalone")
    assert None not in (instance, environment, stack, plex, solo)
    assert instance.name == "McHarbor"
    assert instance.sw_version == "2026.11.2"
    assert environment.name == "Local"
    assert environment.via_device_id == instance.id
    assert stack.via_device_id == environment.id
    assert plex.via_device_id == stack.id
    assert solo.via_device_id == environment.id


async def test_setup_removes_devices_left_by_recreates(hass):
    """Devices earlier versions registered for a recreate's temporary name are dropped."""
    entry = make_entry()
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    names = (
        "plex-old-1765195200",
        "mcharbor-recreate-0123456789ab-d4mq2",
        "0123456789ab_media-plex-1",
        "ab" * 32,
        "gone",
    )
    for name in names:
        registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{IID}_1_container_{name}")}
        )
    await setup(hass, entry, make_client())

    assert _device(hass, entry, f"{IID}_1_container_plex-old-1765195200") is None
    assert _device(hass, entry, f"{IID}_1_container_mcharbor-recreate-0123456789ab-d4mq2") is None
    assert _device(hass, entry, f"{IID}_1_container_0123456789ab_media-plex-1") is None
    assert _device(hass, entry, f"{IID}_1_container_{'ab' * 32}") is None
    # A regular name that is gone stays until the user deletes it.
    assert _device(hass, entry, f"{IID}_1_container_gone") is not None
    assert _device(hass, entry, f"{IID}_1_container_plex") is not None


async def test_only_devices_of_gone_containers_and_stacks_can_be_deleted(hass):
    entry = make_entry()
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    for ident in (f"{IID}_1_container_gone", f"{IID}_stack_gone"):
        registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, ident)})
    await setup(hass, entry, make_client())

    def removable(ident):
        return async_remove_config_entry_device(hass, entry, _device(hass, entry, ident))

    assert await removable(f"{IID}_1_container_gone")
    assert await removable(f"{IID}_stack_gone")
    assert not await removable(f"{IID}_1_container_plex")
    assert not await removable(f"{IID}_stack_media")
    assert not await removable(f"{IID}_1")
    assert not await removable(IID)


async def test_stack_device_stays_while_an_environment_is_unread(hass):
    """A stack may live in an environment that has no data yet; it is not known gone."""
    entry = make_entry()
    entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{IID}_stack_gone")}
    )
    await setup(hass, entry, make_client())
    entry.runtime_data.environments["1"].data = None
    device = _device(hass, entry, f"{IID}_stack_gone")
    assert not await async_remove_config_entry_device(hass, entry, device)


async def test_runtime_data(hass):
    entry = make_entry()
    await setup(hass, entry, make_client())
    data = entry.runtime_data
    assert data.instance_id == IID
    assert data.version == "2026.11.2"
    assert set(data.environments) == {"1"}
    assert len(data.listeners) == 1


async def test_setup_refused_on_commercial_over_broad_key(hass):
    entry = make_entry()
    await setup(hass, entry, make_client(), validate_side_effect=KeyTooBroad())
    assert entry.state is ConfigEntryState.SETUP_ERROR
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"key_too_broad_commercial_{entry.entry_id}")
    assert issue is not None
    assert issue.is_fixable is False
    assert issue.severity is ir.IssueSeverity.ERROR


async def test_setup_warns_on_homelab_over_broad_key(hass):
    entry = make_entry()
    broad = Permissions(
        permissions=NARROW.permissions | {"containers.delete"}, wildcard=False, environments={}
    )
    await setup(hass, entry, make_client(), validation=result(perms=broad, verdict=Verdict.WARN))
    assert entry.state is ConfigEntryState.LOADED
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"key_too_broad_{entry.entry_id}")
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_placeholders == {"extra": "containers.delete"}
    assert API_KEY not in str(issue.translation_placeholders)


async def test_ok_verdict_deletes_issues(hass):
    entry = make_entry()
    registry = ir.async_get(hass)
    for key in ("key_too_broad", "key_too_broad_commercial"):
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{key}_{entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
        )
    await setup(hass, entry, make_client())
    assert entry.state is ConfigEntryState.LOADED
    assert registry.async_get_issue(DOMAIN, f"key_too_broad_{entry.entry_id}") is None
    assert registry.async_get_issue(DOMAIN, f"key_too_broad_commercial_{entry.entry_id}") is None


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (CannotConnect(), ConfigEntryState.SETUP_RETRY),
        (UnsupportedVersion("2020.1.0"), ConfigEntryState.SETUP_ERROR),
        (MissingPermissions(["stacks.view"]), ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_validation_errors_map_to_states(hass, error, state):
    entry = make_entry()
    await setup(hass, entry, make_client(), validate_side_effect=error)
    assert entry.state is state


async def test_invalid_auth_starts_reauth(hass):
    entry = make_entry()
    await setup(hass, entry, make_client(), validate_side_effect=InvalidAuth())
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(hass.config_entries.flow.async_progress_by_handler(DOMAIN))


async def test_auth_failure_on_first_refresh_starts_reauth(hass):
    from custom_components.mcharbor.api.errors import McHarborAuthError

    client = make_client()
    client.get_environments.side_effect = McHarborAuthError("nope")
    entry = make_entry()
    await setup(hass, entry, client, validation=result())
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(
        f["context"]["source"] == "reauth"
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )


async def test_selected_environment_that_is_gone_is_skipped(hass, caplog):
    entry = make_entry(selected=("1", "9"))
    await setup(hass, entry, make_client())
    assert entry.state is ConfigEntryState.LOADED
    assert set(entry.runtime_data.environments) == {"1"}
    assert caplog.text.count("Environment 9") == 1


async def test_failing_environment_still_gets_device(hass):
    client = make_client(envs=[env("1"), env("2", "Edge", agent_status="disconnected")])
    entry = make_entry(selected=("1", "2"))
    await setup(hass, entry, client, validation=result(envs=[env("1"), env("2", "Edge")]))
    assert entry.state is ConfigEntryState.LOADED
    edge = _device(hass, entry, f"{IID}_2")
    assert edge is not None
    assert edge.name == "Edge"
    assert set(entry.runtime_data.environments) == {"1", "2"}


async def test_unload_stops_listeners(hass):
    entry = make_entry()
    handles = await setup(hass, entry, make_client())
    handles.listener.start.assert_called_once()
    coordinator = entry.runtime_data.environments["1"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    handles.listener.stop.assert_awaited_once()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert coordinator._shutdown_requested


async def test_remove_entry_deletes_issues(hass):
    entry = make_entry()
    await setup(hass, entry, make_client(), validate_side_effect=KeyTooBroad())
    await hass.config_entries.async_remove(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(
        DOMAIN, f"key_too_broad_commercial_{entry.entry_id}"
    ) is None


TODAY = frozenset(
    {
        "environments.view",
        "containers.view",
        "stacks.view",
        "events.view",
        "host.view",
        "updates.view",
        "stacks.manage",
        "containers.manage",
        "account.self.manage",
        "alerts.view",
    }
)
ACK_KEY = Permissions(
    permissions=TODAY | {"alerts.acknowledge"}, wildcard=False, environments={}
)


def _unused_issue(hass, entry):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"permission_unused_{entry.entry_id}")


async def test_permission_unused_issue_created(hass):
    entry = make_entry()
    await setup(hass, entry, make_client(), validation=result(perms=ACK_KEY))
    assert entry.state is ConfigEntryState.LOADED
    issue = _unused_issue(hass, entry)
    assert issue is not None
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.translation_key == "permission_unused"
    assert issue.translation_placeholders == {"unused": "alerts.acknowledge (alert_ack)"}
    assert API_KEY not in str(issue.translation_placeholders)


async def test_default_key_no_unused_issue(hass):
    entry = make_entry()
    key = Permissions(permissions=TODAY, wildcard=False, environments={})
    await setup(hass, entry, make_client(), validation=result(perms=key))
    assert entry.state is ConfigEntryState.LOADED
    assert _unused_issue(hass, entry) is None


async def test_old_mcharbor_setup_ok(hass):
    # No `kind` and no alerts.acknowledge: the Permissions defaults of an older server.
    entry = make_entry()
    old = Permissions.from_api({"permissions": sorted(TODAY), "wildcard": False})
    assert old.kind == "user"
    await setup(hass, entry, make_client(), validation=result(perms=old))
    assert entry.state is ConfigEntryState.LOADED
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"key_too_broad_{entry.entry_id}") is None
    assert _unused_issue(hass, entry) is None


async def test_permission_unused_cleared_when_feature_on(hass):
    entry = make_entry()
    await setup(hass, entry, make_client(), validation=result(perms=ACK_KEY))
    assert _unused_issue(hass, entry) is not None
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "features": {"alert_ack": True}}
    )
    with patched(make_client(), validation=result(perms=ACK_KEY)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert _unused_issue(hass, entry) is None


async def test_permission_unused_stays_ignored_after_reload(hass):
    entry = make_entry()
    await setup(hass, entry, make_client(), validation=result(perms=ACK_KEY))
    issue_id = f"permission_unused_{entry.entry_id}"
    assert _unused_issue(hass, entry) is not None
    ir.async_ignore_issue(hass, DOMAIN, issue_id, True)
    assert _unused_issue(hass, entry).dismissed_version is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    with patched(make_client(), validation=result(perms=ACK_KEY)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    issue = _unused_issue(hass, entry)
    assert issue is not None
    assert issue.dismissed_version is not None


async def test_permission_unused_removed_on_entry_remove(hass):
    entry = make_entry()
    await setup(hass, entry, make_client(), validation=result(perms=ACK_KEY))
    assert _unused_issue(hass, entry) is not None
    await hass.config_entries.async_remove(entry.entry_id)
    assert _unused_issue(hass, entry) is None


async def test_setup_failure_cleans_up(hass):
    entry = make_entry()
    entry.add_to_hass(hass)
    with patched(make_client()) as handles, patch.object(
        hass.config_entries, "async_forward_entry_setups", side_effect=RuntimeError("boom")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    handles.listener.stop.assert_awaited_once()
    assert entry.runtime_data.environments["1"]._shutdown_requested


async def test_unload_order_platforms_first(hass):
    entry = make_entry()
    handles = await setup(hass, entry, make_client())
    coordinator = entry.runtime_data.environments["1"]
    order: list[str] = []
    real = hass.config_entries.async_unload_platforms

    async def unload_platforms(*args, **kwargs):
        order.append("platforms")
        return await real(*args, **kwargs)

    async def stop():
        order.append(f"stop:{coordinator._shutdown_requested}")

    handles.listener.stop.side_effect = stop
    with patch.object(hass.config_entries, "async_unload_platforms", unload_platforms):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert order == ["platforms", "stop:False"]
    assert coordinator._shutdown_requested


async def test_unload_continues_when_stop_raises(hass):
    entry = make_entry(selected=("1", "2"))
    client = make_client(envs=[env("1"), env("2", "Edge")])
    handles = await setup(hass, entry, client, validation=result(envs=[env("1"), env("2", "Edge")]))
    coordinators = list(entry.runtime_data.environments.values())
    handles.listener.stop.side_effect = RuntimeError("secret detail")
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert handles.listener.stop.await_count == 2
    assert all(c._shutdown_requested for c in coordinators)


async def test_unload_platform_failure_stops_nothing(hass):
    entry = make_entry()
    handles = await setup(hass, entry, make_client())
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=False):
        await hass.config_entries.async_unload(entry.entry_id)
    handles.listener.stop.assert_not_awaited()
    assert not entry.runtime_data.environments["1"]._shutdown_requested
