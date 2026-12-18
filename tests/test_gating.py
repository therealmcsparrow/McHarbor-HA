"""Offline isolation and per-environment permission gating of controls and updates."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.mcharbor.api.errors import McHarborConnectionError
from custom_components.mcharbor.api.models import Permissions
from custom_components.mcharbor.const import CONF_CONTAINERS, CONF_STACKS, DOMAIN
from custom_components.mcharbor.features import OPTION_FEATURES, entity_features
from custom_components.mcharbor.filters import Selection, estimate
from tests._setup import (
    IID,
    backup_run,
    container,
    env,
    health_record,
    make_client,
    make_entry,
    patched,
    result,
    setup,
    stack,
)

MANAGE_ALL = Permissions(
    permissions=frozenset(
        {"environments.view", "containers.view", "stacks.view", "stacks.manage",
         "containers.manage", "events.view"}
    ),
    wildcard=False,
)
ENV_SCOPED = Permissions(
    permissions=frozenset({"environments.view", "containers.view", "stacks.view"}),
    wildcard=False,
    environments={"1": frozenset({"stacks.manage", "containers.manage"})},
)
ENVS = [env("1"), env("2", name="Remote")]


def _two_env_client():
    client = make_client(envs=ENVS)

    async def stacks(env_id):
        if env_id == "1":
            return [replace(stack(), type="managed")]
        return [replace(stack("other"), environment_id="2", type="managed")]

    async def containers(env_id):
        return [container("plex")] if env_id == "1" else [container("redis", stack="other")]

    client.get_stacks.side_effect = stacks
    client.get_containers.side_effect = containers
    return client


async def _setup(hass, perms):
    client = _two_env_client()
    entry = make_entry(selected=("1", "2"))
    await setup(hass, entry, client, validation=result(envs=ENVS, perms=perms))
    return entry, client


def _entity_id(hass, platform, unique_suffix):
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{IID}_{unique_suffix}")
    return entity_id


async def test_offline_env_makes_its_controls_and_updates_unavailable(hass):
    entry, client = await _setup(hass, MANAGE_ALL)
    mine = {
        "sensor": "stack_media_status",
        "switch": "stack_media_running",
        "button": "stack_media_restart",
        "update": "stack_media_update",
    }
    other = {k: v.replace("media", "other") for k, v in mine.items()}
    for platform, suffix in {**mine}.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state != STATE_UNAVAILABLE
    for platform, suffix in other.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state != STATE_UNAVAILABLE

    # Environment 2 has data; now its refresh fails.
    original = client.get_containers.side_effect

    async def failing(env_id):
        if env_id == "2":
            raise McHarborConnectionError("down")
        return await original(env_id)

    client.get_containers.side_effect = failing
    await entry.runtime_data.environments["2"].async_refresh()
    await hass.async_block_till_done()

    for platform, suffix in other.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state == STATE_UNAVAILABLE, (
            platform
        )
    for platform, suffix in mine.items():
        assert hass.states.get(_entity_id(hass, platform, suffix)).state != STATE_UNAVAILABLE, (
            platform
        )


async def test_env_scoped_manage_gates_buttons_and_install(hass):
    await _setup(hass, ENV_SCOPED)
    registry = er.async_get(hass)
    # Controls only in environment 1.
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_stack_media_restart")
    assert registry.async_get_entity_id("button", DOMAIN, f"{IID}_stack_other_restart") is None
    # Update entities exist in both, but INSTALL is offered only where manage is held.
    mine = hass.states.get(_entity_id(hass, "update", "stack_media_update"))
    other = hass.states.get(_entity_id(hass, "update", "stack_other_update"))
    assert mine.attributes["supported_features"] & UpdateEntityFeature.INSTALL
    assert not other.attributes["supported_features"] & UpdateEntityFeature.INSTALL


async def test_runtime_client_sends_versioned_user_agent(hass):
    manifest = json.loads(
        (Path(__file__).parents[1] / "custom_components" / "mcharbor" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    entry = make_entry()
    handles = await setup(hass, entry, make_client())
    kwargs = handles.client_cls.call_args.kwargs
    assert kwargs["user_agent"] == f"HomeAssistant-McHarbor/{manifest['version']}"


# ---- features and include filters -----------------------------------------------------

FULL = Permissions(
    permissions=frozenset(
        {"environments.view", "containers.view", "stacks.view", "events.view", "host.view",
         "updates.view", "stacks.manage", "containers.manage", "account.self.manage",
         "alerts.view", "backups.view", "approvals.view"}
    ),
    wildcard=False,
)

# Every mcharbor entity on origin/main for the standard fixture (one managed stack "media"
# with the container "plex", a container "standalone" without a stack) and a full key.
MAIN_ENTITIES = frozenset(
    {
        "binary_sensor|inst-1_1_connected",
        "button|inst-1_1_container_plex_restart",
        "button|inst-1_1_container_standalone_restart",
        "button|inst-1_1_restart_all_containers",
        "button|inst-1_1_start_all_containers",
        "button|inst-1_1_stop_all_containers",
        "button|inst-1_stack_media_restart",
        "sensor|inst-1_1_container_plex_cpu",
        "sensor|inst-1_1_container_plex_memory",
        "sensor|inst-1_1_container_plex_state",
        "sensor|inst-1_1_container_standalone_cpu",
        "sensor|inst-1_1_container_standalone_memory",
        "sensor|inst-1_1_container_standalone_state",
        "sensor|inst-1_1_containers_paused",
        "sensor|inst-1_1_containers_running",
        "sensor|inst-1_1_containers_stopped",
        "sensor|inst-1_1_containers_total",
        "sensor|inst-1_1_docker_version",
        "sensor|inst-1_1_firing_alerts",
        "sensor|inst-1_1_host_cpu",
        "sensor|inst-1_1_host_disk",
        "sensor|inst-1_1_host_disk_used",
        "sensor|inst-1_1_host_load_1",
        "sensor|inst-1_1_host_load_15",
        "sensor|inst-1_1_host_load_5",
        "sensor|inst-1_1_host_memory",
        "sensor|inst-1_1_host_memory_used",
        "sensor|inst-1_1_last_boot",
        "sensor|inst-1_1_operating_system",
        "sensor|inst-1_1_stacks_total",
        "sensor|inst-1_stack_media_status",
        "switch|inst-1_1_container_plex_running",
        "switch|inst-1_1_container_standalone_running",
        "switch|inst-1_stack_media_running",
        "update|inst-1_1_container_plex_update",
        "update|inst-1_1_container_standalone_update",
        "update|inst-1_stack_media_update",
    }
)


# Entities of the features that are new in this release. Health and maintenance read what
# a key already holds, and backups needs only backups.view, so all three are on by default
# (spec 4.2) and a default install gains these on top of MAIN_ENTITIES.
HEALTH_ENTITIES = frozenset(
    {
        f"sensor|inst-1_1_container_{name}_{key}"
        for name in ("plex", "standalone")
        for key in ("health", "uptime")
    }
)
BACKUP_ENTITIES = frozenset(
    {
        "sensor|inst-1_1_failed_backups",
        "sensor|inst-1_1_container_plex_last_backup",
        "sensor|inst-1_1_container_standalone_last_backup",
    }
)
MAINTENANCE_ENTITIES = frozenset(
    {"binary_sensor|inst-1_1_maintenance", "calendar|inst-1_1_maintenance_calendar"}
)
ALERT_EVENT_ENTITIES = frozenset({"event|inst-1_1_alerts"})
# One per instance, on the instance device (approvals are global).
APPROVAL_EVENT_ENTITIES = frozenset({"event|inst-1_approvals"})
ADDED_BY_DEFAULT = (
    HEALTH_ENTITIES
    | BACKUP_ENTITIES
    | MAINTENANCE_ENTITIES
    | ALERT_EVENT_ENTITIES
    | APPROVAL_EVENT_ENTITIES
)
DEFAULT_ENTITIES = MAIN_ENTITIES | ADDED_BY_DEFAULT


def _managed(name="media", env_id="1"):
    return replace(stack(name), environment_id=env_id, type="managed")


def _full_client(stacks=None, containers=None):
    client = make_client(
        stacks=stacks if stacks is not None else [_managed()], containers=containers
    )
    # Every container has a health record and one successful backup run.
    listed = client.get_containers.return_value
    client.get_health_summary.return_value = [health_record(c.id, c.name) for c in listed]
    client.get_backup_runs.return_value = [backup_run(c.id, f"run-{c.name}") for c in listed]
    return client


def _entities(hass, entry):
    registry = er.async_get(hass)
    return {
        f"{e.domain}|{e.unique_id}"
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }


def _device_ids(hass, entry):
    return {
        ident
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        for domain, ident in device.identifiers
        if domain == DOMAIN
    }


def _features(**states):
    return {OPTION_FEATURES: states}


async def _setup_full(hass, client=None, **options):
    entry = make_entry(**options)
    await setup(hass, entry, client or _full_client(), validation=result(perms=FULL))
    # The first readings of the feature coordinators run in the background.
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_default_options_keep_previous_entities(hass):
    entry = await _setup_full(hass)
    entities = _entities(hass, entry)
    # Every entity of the previous release is still there, with the same unique id ...
    assert MAIN_ENTITIES <= entities
    # ... and the only additions are those of the new default-on features.
    assert entities == DEFAULT_ENTITIES


async def test_new_features_off_gives_exactly_the_previous_entities(hass):
    entry = await _setup_full(
        hass, **_features(health=False, backups=False, maintenance=False)
    )
    # The event entities belong to the (default-on) alerts and approvals features.
    assert _entities(hass, entry) == (
        MAIN_ENTITIES | ALERT_EVENT_ENTITIES | APPROVAL_EVENT_ENTITIES
    )


async def test_feature_off_removes_controls(hass):
    entry = await _setup_full(hass, **_features(stack_control=False, container_control=False))
    kinds = {e.split("|")[0] for e in _entities(hass, entry)}
    assert "switch" not in kinds
    assert "button" not in kinds  # restart buttons and the bulk buttons
    assert _entities(hass, entry) == {
        e for e in DEFAULT_ENTITIES if e.split("|")[0] not in ("switch", "button")
    }


async def test_container_control_off_keeps_stack_controls(hass):
    entry = await _setup_full(hass, **_features(container_control=False))
    entities = _entities(hass, entry)
    assert "switch|inst-1_stack_media_running" in entities
    assert "button|inst-1_stack_media_restart" in entities
    assert not {e for e in entities if "container_" in e and e.startswith(("switch", "button"))}
    assert "button|inst-1_1_stop_all_containers" not in entities


async def test_update_install_follows_control_features(hass):
    both_off = await _setup_full(hass, **_features(stack_control=False, container_control=False))
    for entity_id in ("update.media_update",):
        state = hass.states.get(entity_id)
        assert state is not None  # the updates feature itself stays on
        assert not state.attributes["supported_features"] & UpdateEntityFeature.INSTALL
    assert "update|inst-1_1_container_plex_update" in _entities(hass, both_off)


async def test_update_install_per_control_feature(hass):
    await _setup_full(hass, **_features(container_control=False))
    assert hass.states.get("update.media_update").attributes[
        "supported_features"
    ] & UpdateEntityFeature.INSTALL


async def test_updates_feature_off_removes_update_entities(hass):
    entry = await _setup_full(hass, **_features(updates=False))
    assert not {e for e in _entities(hass, entry) if e.startswith("update|")}
    assert "switch|inst-1_stack_media_running" in _entities(hass, entry)


async def test_read_only_key_creates_no_controls(hass):
    view_only = replace(FULL, permissions=FULL.permissions - {"stacks.manage", "containers.manage"})
    entry = make_entry()
    await setup(hass, entry, _full_client(), validation=result(perms=view_only))
    kinds = {e.split("|")[0] for e in _entities(hass, entry)}
    assert not kinds & {"switch", "button"}


TWO_STACKS = [_managed("media"), _managed("other")]
TWO_STACK_CONTAINERS = [
    container("plex", stack="media"),
    container("redis", stack="other"),
    container("standalone", stack=None),
]


def _two_stack_client():
    return _full_client(stacks=TWO_STACKS, containers=TWO_STACK_CONTAINERS)


async def test_unfollowed_stack_creates_no_devices(hass):
    entry = await _setup_full(hass, _two_stack_client(), **{CONF_STACKS: ["media"]})
    devices = _device_ids(hass, entry)
    assert f"{IID}_stack_media" in devices
    assert f"{IID}_1_container_plex" in devices
    assert f"{IID}_stack_other" not in devices
    assert f"{IID}_1_container_redis" not in devices
    # Not in the stack, not named: not followed either.
    assert f"{IID}_1_container_standalone" not in devices
    assert not {e for e in _entities(hass, entry) if "other" in e or "redis" in e}


async def test_container_selection_creates_its_stack_device(hass):
    entry = await _setup_full(hass, _two_stack_client(), **{CONF_CONTAINERS: ["redis"]})
    devices = _device_ids(hass, entry)
    assert f"{IID}_1_container_redis" in devices
    assert f"{IID}_stack_other" in devices
    assert f"{IID}_stack_media" not in devices
    assert f"{IID}_1_container_plex" not in devices


async def test_environment_entities_ignore_filters(hass):
    entry = await _setup_full(hass, _two_stack_client(), **{CONF_STACKS: ["nothing-matches"]})
    devices = _device_ids(hass, entry)
    assert devices == {IID, f"{IID}_1"}
    entities = _entities(hass, entry)
    assert not {e for e in entities if "_container_" in e or "_stack_" in e}
    assert "binary_sensor|inst-1_1_connected" in entities
    assert "sensor|inst-1_1_host_cpu" in entities
    assert "button|inst-1_1_restart_all_containers" in entities


def _estimate(entry, perms=FULL):
    data = entry.runtime_data
    sel = Selection.from_options(entry.options)
    enabled = entity_features(perms, entry.options)
    return estimate((c.data for c in data.environments.values()), sel, enabled)


async def test_estimate_matches_setup_default(hass):
    entry = await _setup_full(hass, _two_stack_client())
    counts = _estimate(entry)
    assert counts.entities == len(_entities(hass, entry))
    assert counts.devices == len(_device_ids(hass, entry)) - 1  # the instance device


async def test_estimate_matches_setup_one_stack(hass):
    entry = await _setup_full(hass, _two_stack_client(), **{CONF_STACKS: ["media"]})
    counts = _estimate(entry)
    assert counts.entities == len(_entities(hass, entry))
    assert counts.devices == len(_device_ids(hass, entry)) - 1
    assert counts.entities < _estimate_all(entry)


def _estimate_all(entry):
    """Entities if nothing were filtered out."""
    data = entry.runtime_data
    enabled = entity_features(FULL, entry.options)
    return estimate(
        (c.data for c in data.environments.values()), Selection(), enabled
    ).entities


@pytest.mark.parametrize(
    "off",
    [
        (),
        ("health",),
        ("backups",),
        ("maintenance",),
        ("alerts",),
        ("approvals",),
        ("health", "backups", "maintenance", "alerts", "approvals"),
    ],
    ids=lambda off: "+".join(off) or "all_on",
)
@pytest.mark.parametrize("selection", [{}, {CONF_STACKS: ["media"]}], ids=["all", "one_stack"])
async def test_estimate_matches_setup(hass, off, selection):
    entry = await _setup_full(
        hass,
        _two_stack_client(),
        **selection,
        **_features(**{feature: False for feature in off}),
    )
    counts = _estimate(entry)
    assert counts.entities == len(_entities(hass, entry))
    assert counts.devices == len(_device_ids(hass, entry)) - 1


async def test_estimate_matches_setup_with_controls_off(hass):
    entry = await _setup_full(hass, _two_stack_client(), **_features(container_control=False))
    assert _estimate(entry).entities == len(_entities(hass, entry))


HOST_SENSORS = {
    f"sensor|inst-1_1_{key}"
    for key in (
        "docker_version", "host_cpu", "host_disk", "host_disk_used", "host_load_1",
        "host_load_15", "host_load_5", "host_memory", "host_memory_used", "last_boot",
        "operating_system",
    )
}


async def test_host_feature_off_removes_host_sensors(hass):
    entry = await _setup_full(hass, **_features(host=False))
    assert _entities(hass, entry) == DEFAULT_ENTITIES - HOST_SENSORS


async def test_alerts_feature_off_removes_firing_alerts_sensor(hass):
    entry = await _setup_full(hass, **_features(alerts=False))
    assert _entities(hass, entry) == DEFAULT_ENTITIES - (
        {"sensor|inst-1_1_firing_alerts"} | ALERT_EVENT_ENTITIES
    )


CONTAINER_CONTROLS = {
    e
    for e in MAIN_ENTITIES
    if e.startswith(("switch|", "button|")) and ("_container_" in e or "_all_containers" in e)
}


async def _reload_features(hass, entry, client, **states):
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, **_features(**states)}
    )
    with patched(client, validation=result(perms=FULL)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("feature", "removed"),
    [
        (
            "stack_control",
            {"switch|inst-1_stack_media_running", "button|inst-1_stack_media_restart"},
        ),
        ("container_control", CONTAINER_CONTROLS),
        ("updates", {e for e in MAIN_ENTITIES if e.startswith("update|")}),
        ("host", HOST_SENSORS),
        ("alerts", {"sensor|inst-1_1_firing_alerts"} | ALERT_EVENT_ENTITIES),
        ("approvals", APPROVAL_EVENT_ENTITIES),
        ("health", HEALTH_ENTITIES),
        ("backups", BACKUP_ENTITIES),
        ("maintenance", MAINTENANCE_ENTITIES),
    ],
)
async def test_feature_switched_off_removes_existing_entities(hass, feature, removed):
    client = _full_client()
    entry = await _setup_full(hass, client)
    assert _entities(hass, entry) == DEFAULT_ENTITIES  # an install with defaults

    await _reload_features(hass, entry, client, **{feature: False})

    assert entry.state is ConfigEntryState.LOADED
    assert removed
    assert _entities(hass, entry) == DEFAULT_ENTITIES - removed
    # Switching it on again brings them back.
    await _reload_features(hass, entry, client, **{feature: True})
    assert _entities(hass, entry) == DEFAULT_ENTITIES


async def test_backups_permission_lost_removes_backup_entities(hass):
    client = _full_client()
    entry = await _setup_full(hass, client)
    no_backups = replace(FULL, permissions=FULL.permissions - {"backups.view"})
    with patched(client, validation=result(perms=no_backups)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert _entities(hass, entry) == DEFAULT_ENTITIES - BACKUP_ENTITIES


async def test_approvals_permission_lost_removes_approvals_event(hass):
    client = _full_client()
    entry = await _setup_full(hass, client)
    no_approvals = replace(FULL, permissions=FULL.permissions - {"approvals.view"})
    with patched(client, validation=result(perms=no_approvals)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert _entities(hass, entry) == DEFAULT_ENTITIES - APPROVAL_EVENT_ENTITIES
    assert entry.runtime_data.approvals_feed is None


async def test_read_only_key_removes_existing_controls_on_reload(hass):
    client = _full_client()
    entry = await _setup_full(hass, client)
    view_only = replace(FULL, permissions=FULL.permissions - {"stacks.manage", "containers.manage"})
    with patched(client, validation=result(perms=view_only)):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    kinds = {e.split("|")[0] for e in _entities(hass, entry)}
    assert not kinds & {"switch", "button"}


async def test_estimate_matches_setup_with_sensor_features_off(hass):
    entry = await _setup_full(
        hass, _two_stack_client(), **_features(host=False, alerts=False)
    )
    counts = _estimate(entry)
    assert counts.entities == len(_entities(hass, entry))
    assert counts.devices == len(_device_ids(hass, entry)) - 1
    assert counts.entities < _estimate_all_on(entry)


def _estimate_all_on(entry):
    data = entry.runtime_data
    return estimate(
        (c.data for c in data.environments.values()), Selection(), entity_features(FULL, {})
    ).entities
