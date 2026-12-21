"""Tests for the update coordinator and the update entities."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborAuthError,
    McHarborConnectionError,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import ApprovalHold, ServiceUpdate, UpdateInfo
from custom_components.mcharbor.const import (
    CONF_UPDATE_INTERVAL_HOURS,
    UPDATE_CHECK_DEBOUNCE,
    UPDATE_RETRY_INTERVAL,
)
from custom_components.mcharbor.update import VERSION_LABEL, image_tag, image_versions
from tests._setup import container, make_client, make_entry, pre_enable, result, setup, stack
from tests.test_switch import MANAGE

HOLD = ApprovalHold(
    approval_id="appr-3", category="stack", required_approvers=1,
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
)
VIEW_ONLY = replace(MANAGE, permissions=MANAGE.permissions - {"stacks.manage", "containers.manage"})
SHA_A = "sha256:" + "a" * 64
SHA_B = "sha256:" + "b" * 64


def _managed(name="media", **kw):
    return replace(stack(name), type="managed", **kw)


def _client(stacks=None, containers=None):
    client = make_client(
        stacks=stacks if stacks is not None else [_managed()], containers=containers
    )
    client.check_stack_updates.return_value = {"media": UpdateInfo(True, None, None)}
    client.check_container_updates.return_value = {
        "id-plex": UpdateInfo(True, SHA_A, SHA_B),
    }
    return client


async def _setup(hass, client=None, perms=MANAGE, enable_plex=False, options=None):
    client = client or _client()
    entry = make_entry()
    entry.add_to_hass(hass)
    if options:
        hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    if enable_plex:
        pre_enable(hass, entry, "update", "1_container_plex_update", "plex_update")
    await setup(hass, entry, client, validation=result(perms=perms))
    return entry, client


async def _check(hass, entry):
    await entry.runtime_data.updates["1"].async_refresh()
    await hass.async_block_till_done()


async def _install(hass, entity_id):
    await hass.services.async_call("update", "install", {"entity_id": entity_id}, blocking=True)


async def test_update_check_only_for_registered(hass):
    entry, client = await _setup(hass, enable_plex=True)
    await _check(hass, entry)
    client.check_stack_updates.assert_awaited_with("1", ["media"])
    # The container is mapped to its current id; the standalone one is not enabled.
    client.check_container_updates.assert_awaited_with("1", ["id-plex"])
    state = hass.states.get("update.media_update")
    assert state.state == "on"
    assert state.attributes["installed_version"] == "current"
    assert state.attributes["latest_version"] == "update available"
    plex = hass.states.get("update.plex_update")
    assert plex.state == "on"
    # The test image is `img`, so the tag is `latest`.
    assert plex.attributes["installed_version"] == f"latest ({'a' * 12})"
    assert plex.attributes["latest_version"] == f"latest ({'b' * 12})"


async def test_no_check_when_nothing_enabled(hass):
    entry, client = await _setup(hass, client=_client(stacks=[stack()]))
    await _check(hass, entry)
    client.check_stack_updates.assert_not_awaited()
    client.check_container_updates.assert_not_awaited()


async def test_discovered_stack_has_no_update_entity(hass):
    client = _client(stacks=[replace(stack(), type="external")])
    await _setup(hass, client)
    assert hass.states.get("update.media_update") is None
    protected = _client(stacks=[_managed(protected=True)])
    await _setup(hass, protected)
    assert hass.states.get("update.media_update") is None


async def test_protected_container_has_no_update_entity(hass):
    client = _client(containers=[replace(container("plex"), protected=True)])
    await _setup(hass, client, enable_plex=True)
    assert hass.states.get("update.plex_update") is None


async def test_container_update_entity_disabled_by_default(hass):
    await _setup(hass)
    assert hass.states.get("update.plex_update") is None


async def test_registration_triggers_debounced_check(hass):
    entry, client = await _setup(hass)
    client.check_stack_updates.assert_not_awaited()  # setup never waits on checks
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    client.check_stack_updates.assert_awaited_with("1", ["media"])
    assert hass.states.get("update.media_update").state == "on"


async def test_stack_update_install_calls_update(hass):
    entry, client = await _setup(hass)
    await _check(hass, entry)
    await _install(hass, "update.media_update")
    client.stack_action.assert_awaited_once_with("1", "media", "update")


async def test_container_update_install_calls_recreate_with_pull(hass):
    entry, client = await _setup(hass, enable_plex=True)
    client.get_containers.return_value = [container("plex", cid="recreated")]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    client.check_container_updates.return_value = {"recreated": UpdateInfo(True, SHA_A, SHA_B)}
    await _check(hass, entry)
    client.check_container_updates.assert_awaited_with("1", ["recreated"])
    await _install(hass, "update.plex_update")
    client.recreate_container.assert_awaited_once_with("1", "recreated")


async def test_update_without_manage_has_no_install_feature(hass):
    entry, client = await _setup(hass, perms=VIEW_ONLY, enable_plex=True)
    for entity_id in ("update.media_update", "update.plex_update"):
        state = hass.states.get(entity_id)
        assert state is not None
        assert not state.attributes["supported_features"] & UpdateEntityFeature.INSTALL


async def test_update_with_manage_has_install_feature(hass):
    await _setup(hass)
    state = hass.states.get("update.media_update")
    assert state.attributes["supported_features"] & UpdateEntityFeature.INSTALL


async def test_install_failure_not_retried(hass):
    entry, client = await _setup(hass)
    await _check(hass, entry)
    client.stack_action.side_effect = McHarborApiError("boom", 500)
    with pytest.raises(HomeAssistantError) as exc:
        await _install(hass, "update.media_update")
    assert exc.value.translation_key == "action_failed"
    assert client.stack_action.await_count == 1


async def test_install_permission_error(hass):
    entry, client = await _setup(hass)
    await _check(hass, entry)
    client.stack_action.side_effect = McHarborPermissionError("x", permission="stacks.manage")
    with pytest.raises(HomeAssistantError) as exc:
        await _install(hass, "update.media_update")
    assert exc.value.translation_key == "permission_denied"


async def test_install_approval_tracked(hass):
    entry, client = await _setup(hass)
    await _check(hass, entry)
    client.stack_action.side_effect = McHarborApprovalRequired(HOLD)
    with patch.object(entry.runtime_data.approvals, "track") as track:
        await _install(hass, "update.media_update")
    args, kwargs = track.call_args
    assert args == (HOLD,)
    assert kwargs["label"] == "Update stack media"
    assert kwargs["entity_id"] == "update.media_update"


async def test_install_refreshes_update_coordinator(hass):
    entry, client = await _setup(hass)
    await _check(hass, entry)
    client.check_stack_updates.reset_mock()
    client.check_stack_updates.return_value = {"media": UpdateInfo(False, None, None)}
    await _install(hass, "update.media_update")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    client.check_stack_updates.assert_awaited_with("1", ["media"])
    assert hass.states.get("update.media_update").state == "off"


async def test_install_on_gone_container_raises_without_api_call(hass):
    entry, client = await _setup(hass, enable_plex=True)
    coordinator = entry.runtime_data.environments["1"]
    coordinator.data = replace(coordinator.data, containers={})
    entity = hass.data["entity_components"]["update"].get_entity("update.plex_update")
    with pytest.raises(HomeAssistantError) as exc:
        await entity.async_install(None, False)
    assert exc.value.translation_key == "action_failed"
    client.recreate_container.assert_not_awaited()


async def test_install_on_a_stack_no_longer_managed_raises_without_api_call(hass):
    entry, client = await _setup(hass)
    coordinator = entry.runtime_data.environments["1"]
    media = replace(coordinator.data.stacks["media"], type="compose")
    coordinator.data = replace(coordinator.data, stacks={"media": media})
    entity = hass.data["entity_components"]["update"].get_entity("update.media_update")
    with pytest.raises(HomeAssistantError) as exc:
        await entity.async_install(None, False)
    assert exc.value.translation_key == "action_failed"
    client.stack_action.assert_not_awaited()


async def test_gone_container_is_skipped_in_check(hass):
    entry, client = await _setup(hass, enable_plex=True)
    client.get_containers.return_value = []
    client.check_container_updates.reset_mock()
    await _check(hass, entry)
    client.check_container_updates.assert_not_awaited()


async def test_failed_check_is_unknown_not_up_to_date(hass):
    entry, client = await _setup(hass, enable_plex=True)
    long_error = "rate limited " + "x" * 400
    client.check_stack_updates.return_value = {
        "media": UpdateInfo(False, None, None, error=long_error)
    }
    client.check_container_updates.return_value = {
        "id-plex": UpdateInfo(False, SHA_A, None, error="registry down")
    }
    await _check(hass, entry)
    media = hass.states.get("update.media_update")
    assert media.state == STATE_UNKNOWN
    assert media.attributes["installed_version"] is None
    assert media.attributes["latest_version"] is None
    assert media.attributes["check_error"] == long_error[:200]
    plex = hass.states.get("update.plex_update")
    assert plex.state == STATE_UNKNOWN
    assert plex.attributes["check_error"] == "registry down"


async def test_up_to_date_container_has_equal_versions(hass):
    entry, client = await _setup(hass, enable_plex=True)
    client.check_container_updates.return_value = {
        "id-plex": UpdateInfo(False, SHA_A, None)
    }
    await _check(hass, entry)
    plex = hass.states.get("update.plex_update")
    assert plex.state == "off"
    assert "check_error" not in plex.attributes


async def test_no_result_yet_is_unknown(hass):
    await _setup(hass)
    state = hass.states.get("update.media_update")
    assert state.state == STATE_UNKNOWN
    assert state.attributes["installed_version"] is None


@pytest.mark.parametrize(
    "error",
    [McHarborConnectionError("x"), McHarborApiError("x", 500), McHarborPermissionError("x")],
)
async def test_check_failure_makes_entities_unavailable(hass, error):
    entry, client = await _setup(hass)
    client.check_stack_updates.side_effect = error
    await _check(hass, entry)
    assert hass.states.get("update.media_update").state == STATE_UNAVAILABLE
    # The environment's other entities are unaffected.
    assert hass.states.get("button.media_restart").state != STATE_UNAVAILABLE


async def test_check_failure_log_has_class_name_only(hass, caplog):
    entry, client = await _setup(hass)
    client.check_stack_updates.side_effect = McHarborApiError("secret-detail", 500)
    await _check(hass, entry)
    assert "secret-detail" not in caplog.text


async def test_check_auth_error_raises_auth_failed(hass):
    entry, client = await _setup(hass)
    client.check_stack_updates.side_effect = McHarborAuthError("nope")
    with pytest.raises(ConfigEntryAuthFailed):
        await entry.runtime_data.updates["1"]._async_update_data()


async def test_check_failure_raises_update_failed(hass):
    entry, client = await _setup(hass)
    client.check_stack_updates.side_effect = McHarborConnectionError("x")
    with pytest.raises(UpdateFailed):
        await entry.runtime_data.updates["1"]._async_update_data()


async def test_interval_from_options(hass):
    entry, _ = await _setup(hass, options={CONF_UPDATE_INTERVAL_HOURS: 12})
    assert entry.runtime_data.updates["1"].update_interval == timedelta(hours=12)


async def test_interval_default(hass):
    entry, _ = await _setup(hass)
    assert entry.runtime_data.updates["1"].update_interval == timedelta(hours=6)


async def test_unload_shuts_down_update_coordinators(hass):
    entry, _ = await _setup(hass)
    coordinator = entry.runtime_data.updates["1"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert coordinator._shutdown_requested


async def _tick(hass, freezer, delta):
    freezer.tick(delta)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


async def test_failed_check_retries_sooner_then_restores_interval(hass, freezer):
    """After an UpdateFailed the retry interval applies until a check succeeds (R-4)."""
    entry, client = await _setup(hass)
    await _tick(hass, freezer, timedelta(seconds=30))
    updates = entry.runtime_data.updates["1"]
    configured = updates.update_interval
    assert configured == timedelta(hours=6)
    assert hass.states.get("update.media_update").state != STATE_UNAVAILABLE
    client.check_stack_updates.side_effect = McHarborConnectionError("x")
    await _check(hass, entry)
    assert hass.states.get("update.media_update").state == STATE_UNAVAILABLE
    assert updates.update_interval == UPDATE_RETRY_INTERVAL
    # Server is healthy again: the retry, far before 6 h, recovers the entity.
    client.check_stack_updates.side_effect = None
    client.check_stack_updates.return_value = {"media": UpdateInfo(False, None, None)}
    await _tick(hass, freezer, UPDATE_RETRY_INTERVAL + timedelta(seconds=1))
    assert hass.states.get("update.media_update").state != STATE_UNAVAILABLE
    assert updates.update_interval == configured


async def test_failed_check_keeps_retry_interval_while_failing(hass, freezer):
    entry, client = await _setup(hass)
    updates = entry.runtime_data.updates["1"]
    client.check_stack_updates.side_effect = McHarborConnectionError("x")
    await _check(hass, entry)
    await _tick(hass, freezer, UPDATE_RETRY_INTERVAL + timedelta(seconds=1))
    assert updates.update_interval == UPDATE_RETRY_INTERVAL
    assert not updates.last_update_success


async def test_env_recovery_requests_update_check(hass, freezer):
    """When the environment goes from failed to OK, the failed check is retried (R-4)."""
    entry, client = await _setup(hass)
    await _tick(hass, freezer, timedelta(seconds=30))
    env = entry.runtime_data.environments["1"]
    updates = entry.runtime_data.updates["1"]
    client.check_stack_updates.side_effect = McHarborConnectionError("x")
    await _check(hass, entry)
    assert not updates.last_update_success
    client.check_stack_updates.side_effect = None
    client.check_stack_updates.return_value = {"media": UpdateInfo(False, None, None)}
    client.get_containers.side_effect = McHarborConnectionError("x")
    await env.async_refresh()
    assert not env.last_update_success
    client.get_containers.side_effect = None
    await env.async_refresh()
    assert env.last_update_success
    await _tick(hass, freezer, timedelta(seconds=UPDATE_CHECK_DEBOUNCE + 1))
    assert updates.last_update_success


async def test_install_reports_up_to_date_when_it_ends(hass):
    """After a recreate the check uses the new id, even before the snapshot has it."""
    entry, client = await _setup(hass, enable_plex=True)
    await _check(hass, entry)
    assert hass.states.get("update.plex_update").state == "on"
    # McHarbor recreated the container: a new id, and the new image is current.
    client.get_containers.return_value = [container("plex", cid="recreated")]
    client.check_container_updates.return_value = {"recreated": UpdateInfo(False, SHA_B, SHA_B)}
    await _install(hass, "update.plex_update")
    # No timer fired: the state is right as soon as the install call returns.
    client.check_container_updates.assert_awaited_with("1", ["recreated"])
    state = hass.states.get("update.plex_update")
    assert state.state == "off"
    assert state.attributes["installed_version"] == f"latest ({'b' * 12})"


async def test_approved_update_is_checked_after_it_runs(hass, freezer):
    entry, client = await _setup(hass, enable_plex=True)
    await _check(hass, entry)
    client.recreate_container.side_effect = McHarborApprovalRequired(
        replace(HOLD, category="containers")
    )
    await _install(hass, "update.plex_update")
    item = entry.runtime_data.approvals._tracked["appr-3"]
    client.get_containers.return_value = [container("plex", cid="recreated")]
    client.check_container_updates.return_value = {"recreated": UpdateInfo(False, SHA_B, SHA_B)}
    await entry.runtime_data.approvals._finish(item, "executed", refresh=True)
    await _tick(hass, freezer, timedelta(seconds=UPDATE_CHECK_DEBOUNCE + 1))
    client.check_container_updates.assert_awaited_with("1", ["recreated"])
    assert hass.states.get("update.plex_update").state == "off"


# ---- version text ------------------------------------------------------------


@pytest.mark.parametrize(
    ("image", "tag"),
    [
        ("nginx", "latest"),
        ("nginx:1.27", "1.27"),
        ("ghcr.io/home-assistant/home-assistant:stable", "stable"),
        ("registry:5000/team/app", "latest"),
        ("registry:5000/team/app:2.1", "2.1"),
        ("nginx:1.27@sha256:abc", "1.27"),
        ("nginx@sha256:abc", None),
        ("sha256:abc", None),
        ("", None),
    ],
)
def test_image_tag(image, tag):
    assert image_tag(image) == tag


def _labelled(name="plex", version="1.41.2", image="plexinc/pms-docker:latest", **kw):
    c = container(name, image=image, **kw)
    labels = {**c.labels, VERSION_LABEL: version, "com.docker.compose.service": name}
    return replace(c, labels=labels)


def test_versions_use_the_version_label():
    plex = _labelled()
    assert image_versions(plex, None, SHA_A, SHA_A, False) == ("1.41.2", "1.41.2")
    assert image_versions(plex, None, SHA_A, SHA_B, True) == ("1.41.2", f"latest ({'b' * 12})")


def test_versions_without_label_name_the_tag():
    web = container("web", image="nginx:1.27")
    assert image_versions(web, None, SHA_A, SHA_B, True) == (
        f"1.27 ({'a' * 12})",
        f"1.27 ({'b' * 12})",
    )


def test_versions_without_remote_show_no_update():
    assert image_versions(_labelled(), None, SHA_A, None, True) == ("1.41.2", "1.41.2")


async def test_container_update_shows_version_label(hass):
    client = _client(containers=[_labelled(version="1.41.2")])
    entry, _ = await _setup(hass, client=client, enable_plex=True)
    await _check(hass, entry)
    plex = hass.states.get("update.plex_update")
    assert plex.state == "on"
    assert plex.attributes["installed_version"] == "1.41.2"
    assert plex.attributes["latest_version"] == f"latest ({'b' * 12})"


def _svc(name, cid, current, remote, image="img"):
    return ServiceUpdate(
        name=name,
        container_id=cid,
        image=image,
        current=current,
        remote=remote,
        update_available=current != remote,
    )


async def test_single_service_stack_shows_its_versions(hass):
    client = _client(containers=[_labelled()])
    client.check_stack_updates.return_value = {
        "media": UpdateInfo(True, None, None, services=(_svc("plex", "id-plex", SHA_A, SHA_B),))
    }
    entry, _ = await _setup(hass, client=client)
    await _check(hass, entry)
    state = hass.states.get("update.media_update")
    assert state.state == "on"
    assert state.attributes["installed_version"] == "1.41.2"
    assert state.attributes["latest_version"] == f"latest ({'b' * 12})"
    assert state.attributes["release_summary"] == f"plex: 1.41.2 → latest ({'b' * 12})"


async def test_multi_service_stack_names_the_updated_service(hass):
    client = _client(
        containers=[
            _labelled("app", version="2.0.1", image="app:2"),
            _labelled("db", version="16.4", image="postgres:16"),
            _labelled("cache", version="7.4", image="redis:7"),
        ]
    )
    client.check_stack_updates.return_value = {
        "media": UpdateInfo(
            True,
            None,
            None,
            services=(
                _svc("app", "id-app", SHA_A, SHA_A),
                # Matched by id prefix: McHarbor may send the short id.
                _svc("db", "id-d", SHA_A, SHA_B),
                _svc("cache", None, SHA_A, SHA_B),
            ),
        )
    }
    entry, _ = await _setup(hass, client=client)
    await _check(hass, entry)
    state = hass.states.get("update.media_update")
    assert state.state == "on"
    assert state.attributes["installed_version"] == "db: 16.4"
    assert state.attributes["latest_version"] == f"db: 16 ({'b' * 12}) (+1 more)"
    summary = state.attributes["release_summary"]
    assert summary.splitlines()[0] == f"db: 16.4 → 16 ({'b' * 12})"
    # `cache` has no id: found by its compose project and service labels.
    assert summary.splitlines()[1] == f"cache: 7.4 → 7 ({'b' * 12})"


async def test_multi_service_stack_up_to_date(hass):
    client = _client(
        containers=[_labelled("app", version="2.0.1"), _labelled("db", version="16.4")]
    )
    client.check_stack_updates.return_value = {
        "media": UpdateInfo(
            False,
            None,
            None,
            services=(_svc("app", "id-app", SHA_A, SHA_A), _svc("db", "id-db", SHA_B, SHA_B)),
        )
    }
    entry, _ = await _setup(hass, client=client)
    await _check(hass, entry)
    state = hass.states.get("update.media_update")
    assert state.state == "off"
    assert state.attributes["installed_version"] == "app: 2.0.1"
    assert state.attributes["latest_version"] == "app: 2.0.1"
    assert state.attributes["release_summary"] is None
