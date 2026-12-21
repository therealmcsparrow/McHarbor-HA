"""Tests for the sensors."""

from __future__ import annotations

from dataclasses import replace

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.mcharbor.api.errors import McHarborPermissionError
from custom_components.mcharbor.api.models import Container, HostDisk, Permissions
from custom_components.mcharbor.const import CONF_FEATURES, DOMAIN
from tests._setup import (
    HOST_INFO,
    IID,
    NARROW,
    PROJECT,
    backup_run,
    container,
    health_record,
    make_client,
    make_entry,
    pre_enable,
    result,
    setup,
    stack,
)


async def test_containers_running_count(hass):
    client = make_client(
        containers=[container("a"), container("b", state="exited"), container("c")]
    )
    await setup(hass, make_entry(), client)
    assert hass.states.get("sensor.local_containers_running").state == "2"


async def test_stack_status(hass):
    await setup(hass, make_entry(), make_client())
    state = hass.states.get("sensor.media_status")
    assert state.state == "running"
    assert state.attributes["options"] == ["running", "partial", "stopped", "unknown"]


async def test_stack_status_unknown_value_maps_to_unknown(hass):
    client = make_client(stacks=[stack(status="weird")])
    await setup(hass, make_entry(), client)
    assert hass.states.get("sensor.media_status").state == "unknown"


async def test_container_entities_disabled_by_default(hass):
    await setup(hass, make_entry(), make_client())
    registry = er.async_get(hass)
    for key in ("state", "cpu", "memory"):
        uid = f"{IID}_1_container_plex_{key}"
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, uid)
        assert entity_id is not None
        entry = registry.async_get(entity_id)
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


async def test_container_state_and_health_attribute(hass):
    client = make_client(containers=[container("plex", status="Up 2 hours (healthy)")])
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client)
    state = hass.states.get("sensor.plex_state")
    assert state.state == "running"
    assert state.attributes["health"] == "healthy"
    assert "unknown" in state.attributes["options"]


async def test_container_unknown_state_maps_to_unknown(hass):
    client = make_client(containers=[container("plex", state="weird")])
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client)
    assert hass.states.get("sensor.plex_state").state == "unknown"


async def test_enabling_cpu_sensor_turns_on_stats(hass):
    client = make_client()
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_cpu", "plex_cpu")
    pre_enable(hass, entry, "sensor", "1_container_plex_memory", "plex_memory")
    await setup(hass, entry, client)
    coordinator = entry.runtime_data.environments["1"]
    assert coordinator.stats_wanted
    await coordinator.async_refresh()
    assert hass.states.get("sensor.plex_cpu").state == "12.5"
    assert hass.states.get("sensor.plex_memory").state == "33.0"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not coordinator.stats_wanted


async def test_no_stats_requested_when_sensors_disabled(hass):
    entry = make_entry()
    await setup(hass, entry, make_client())
    assert not entry.runtime_data.environments["1"].stats_wanted


async def test_new_container_after_setup_adds_entities(hass):
    client = make_client()
    entry = make_entry()
    await setup(hass, entry, client)
    client.get_containers.return_value = [
        *client.get_containers.return_value,
        container("sonarr", stack="arr"),
    ]
    client.get_stacks.return_value = [stack(), stack("arr")]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get("sensor.arr_status").state == "running"
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{IID}_1_container_sonarr_state")
    devices = dr.async_get(hass)
    sonarr = devices.async_get_device_by_identifier(
        (DOMAIN, f"{IID}_1_container_sonarr"), entry.entry_id
    )
    arr = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_stack_arr"), entry.entry_id)
    assert sonarr is not None
    assert sonarr.via_device_id == arr.id


async def test_vanished_stack_unavailable(hass):
    client = make_client()
    entry = make_entry()
    await setup(hass, entry, client)
    assert hass.states.get("sensor.media_status").state == "running"
    client.get_stacks.return_value = []
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.media_status").state == "unavailable"


async def test_vanished_container_unavailable(hass):
    client = make_client()
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client)
    client.get_containers.return_value = []
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.plex_state").state == "unavailable"


async def test_container_seen_before_its_stack_is_reparented_to_it(hass):
    client = make_client(containers=[container("plex")], stacks=[])
    entry = make_entry()
    await setup(hass, entry, client)
    devices = dr.async_get(hass)
    ident = (DOMAIN, f"{IID}_1_container_plex")
    env_dev = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_1"), entry.entry_id)
    first = devices.async_get_device_by_identifier(ident, entry.entry_id)
    assert first is not None
    assert first.via_device_id == env_dev.id

    client.get_stacks.return_value = [stack()]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    plex = devices.async_get_device_by_identifier(ident, entry.entry_id)
    media = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_stack_media"), entry.entry_id)
    assert plex is not None
    assert plex.via_device_id == media.id


async def test_devices_and_states_survive_a_container_update(hass):
    """A recreate, step by step as McHarbor lists it, changes no device and no parent."""
    raw = {"Id": "id-plex", "Names": ["/plex"], "Image": "img", "State": "running",
           "Labels": {PROJECT: "media"}}
    old = {**raw, "Names": ["/plex-old-1765195200"], "State": "exited"}
    helper = {"Id": "h", "Names": ["/hungry_wozniak"], "State": "running",
              "Labels": {"com.mcharbor.helper": "host-command"}}
    temp = {**raw, "Id": "new", "Names": ["/mcharbor-recreate-0123456789ab-x"], "State": "created"}
    new = {**raw, "Id": "new"}

    client = make_client(containers=[Container.from_api(raw)])
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_container_plex_state", "plex_state")
    await setup(hass, entry, client)
    registry = dr.async_get(hass)

    def devices():
        found = dr.async_entries_for_config_entry(registry, entry.entry_id)
        return {d.id: (d.identifiers, d.via_device_id) for d in found}

    before = devices()
    plex = registry.async_get_device_by_identifier(
        (DOMAIN, f"{IID}_1_container_plex"), entry.entry_id
    )
    media = registry.async_get_device_by_identifier((DOMAIN, f"{IID}_stack_media"), entry.entry_id)
    assert plex.via_device_id == media.id

    unnamed = {**raw, "Id": "ab" * 32, "Names": []}
    for step in ([old, helper], [old, temp], [old, new], [unnamed, new], [new]):
        client.get_containers.return_value = [Container.from_api(c) for c in step]
        await entry.runtime_data.environments["1"].async_refresh()
        await hass.async_block_till_done()
        assert devices() == before
        assert hass.states.get("sensor.plex_state").state != "unavailable"
    assert hass.states.get("sensor.plex_state").state == "running"


async def test_container_whose_stack_is_never_listed_stays_under_environment(hass):
    client = make_client(containers=[container("plex")], stacks=[])
    entry = make_entry()
    await setup(hass, entry, client)
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    devices = dr.async_get(hass)
    env_dev = devices.async_get_device_by_identifier((DOMAIN, f"{IID}_1"), entry.entry_id)
    plex = devices.async_get_device_by_identifier(
        (DOMAIN, f"{IID}_1_container_plex"), entry.entry_id
    )
    assert plex.via_device_id == env_dev.id
    assert er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{IID}_1_container_plex_state"
    )


# ---- environment counts ------------------------------------------------------


async def test_environment_counts(hass):
    client = make_client(
        containers=[
            container("a"),
            container("b", state="exited"),
            container("c", state="created"),
            container("d", state="paused"),
            container("e", stack=None),
        ],
        stacks=[stack("media"), stack("tools")],
    )
    entry = make_entry()
    entry.add_to_hass(hass)
    pre_enable(hass, entry, "sensor", "1_containers_paused", "local_containers_paused")
    await setup(hass, entry, client)
    assert hass.states.get("sensor.local_containers_running").state == "2"
    assert hass.states.get("sensor.local_containers_stopped").state == "2"
    assert hass.states.get("sensor.local_containers_paused").state == "1"
    assert hass.states.get("sensor.local_containers").state == "5"
    assert hass.states.get("sensor.local_stacks").state == "2"


# ---- host ----------------------------------------------------------------------

HOST = Permissions(
    permissions=NARROW.permissions | {"host.view"}, wildcard=False, environments={}
)


async def _setup_host(hass, client, *enable):
    entry = make_entry()
    entry.add_to_hass(hass)
    for key in enable:
        pre_enable(hass, entry, "sensor", f"1_{key}", f"local_{key}")
    await setup(hass, entry, client, validation=result(perms=HOST))
    return entry


async def test_no_host_sensors_without_host_view(hass):
    client = make_client()
    await setup(hass, make_entry(), client)
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{IID}_1_host_cpu") is None
    client.get_host_info.assert_not_awaited()


async def test_host_sensors(hass):
    client = make_client()
    await _setup_host(hass, client, "host_memory_used", "host_load_5", "host_disk_used")
    assert hass.states.get("sensor.local_host_cpu").state == "12.34"
    assert hass.states.get("sensor.local_host_memory").state == "45.6"
    used = hass.states.get("sensor.local_host_memory_used")
    # Pre-enabled by hand, so the suggested GiB unit is not stored: raw bytes.
    assert int(used.state) == 4 * 1024**3
    assert used.attributes["total"] == 16 * 1024**3
    assert hass.states.get("sensor.local_host_load_1_min").state == "0.5"
    assert hass.states.get("sensor.local_host_load_5").state == "0.75"
    disk = hass.states.get("sensor.local_host_disk")
    assert disk.state == "40.0" and disk.attributes["path"] == "/"
    assert int(hass.states.get("sensor.local_host_disk_used").state) == 200 * 1024**3
    assert hass.states.get("sensor.local_docker_version").state == "27.3.1"
    system = hass.states.get("sensor.local_operating_system")
    assert system.state == "Debian GNU/Linux 12 (bookworm)"
    assert system.attributes["kernel"] == "6.1.0-28-amd64"
    assert system.attributes["cpus"] == 8


async def test_host_load_15_disabled_by_default(hass):
    await _setup_host(hass, make_client())
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{IID}_1_host_load_15")
    assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_host_disk_unavailable_when_not_read(hass):
    client = make_client()
    client.get_host_disk.return_value = HostDisk(
        state="unsupported", path=None, used=None, total=None, percent=None
    )
    await _setup_host(hass, client)
    assert hass.states.get("sensor.local_host_disk").state == "unavailable"
    assert hass.states.get("sensor.local_host_cpu").state == "12.34"


async def test_host_last_boot_is_stable_between_polls(hass):
    client = make_client()
    entry = await _setup_host(hass, client)
    first = hass.states.get("sensor.local_last_boot").state
    boot = dt_util.parse_datetime(first)
    assert abs((dt_util.utcnow() - boot).total_seconds() - 3600) < 5
    # The next poll reads uptime a few seconds later: the same boot.
    client.get_host_info.return_value = replace(HOST_INFO, uptime=3610)
    await entry.runtime_data.hosts["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.local_last_boot").state == first
    # A reboot moves it.
    client.get_host_info.return_value = replace(HOST_INFO, uptime=10)
    await entry.runtime_data.hosts["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.local_last_boot").state != first


# ---- health, uptime and backups ------------------------------------------------------

WITH_BACKUPS = replace(NARROW, permissions=NARROW.permissions | {"backups.view"})


def _insight_client(containers=None, runs=(), health=None):
    client = make_client(
        containers=containers
        if containers is not None
        else [
            container("plex", cid="c1", status="Up 2 hours (healthy)"),
            container("standalone", stack=None, cid="c2"),
        ]
    )
    client.get_health_summary.return_value = (
        health
        if health is not None
        else [health_record("c1", "plex"), health_record("c2", "standalone", uptime=100)]
    )
    client.get_backup_runs.return_value = list(runs)
    return client


async def _setup_insights(hass, client, perms=WITH_BACKUPS, **options):
    entry = make_entry(**options)
    await setup(hass, entry, client, validation=result(perms=perms))
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def test_health_enum_from_live_list(hass):
    client = _insight_client(
        containers=[
            container("plex", status="Up 2 hours (healthy)"),
            container("web", status="Up 5 minutes (unhealthy)"),
            container("api", status="Up 3 seconds (health: starting)"),
            container("standalone", stack=None, status="Up 2 hours"),
        ]
    )
    await _setup_insights(hass, client)
    states = {
        name: hass.states.get(f"sensor.{name}_health")
        for name in ("plex", "web", "api", "standalone")
    }
    assert {n: s.state for n, s in states.items()} == {
        "plex": "healthy",
        "web": "unhealthy",
        "api": "starting",
        "standalone": "none",
    }
    assert states["plex"].attributes["options"] == ["healthy", "unhealthy", "starting", "none"]
    # No extra poll: it comes from the live container list.
    assert client.get_health_summary.await_count == 1


async def test_uptime_equals_uptime_percent(hass):
    await _setup_insights(hass, _insight_client())
    state = hass.states.get("sensor.plex_uptime")
    assert float(state.state) == 99.5
    assert state.attributes["unit_of_measurement"] == "%"
    assert state.attributes["outages"] == 2
    assert state.attributes["downtime_minutes"] == 42.5
    assert state.attributes["observed_days"] == 5
    assert dt_util.parse_datetime(state.attributes["last_failure_at"]) == dt_util.parse_datetime(
        "2026-12-17T03:04:05Z"
    )
    assert float(hass.states.get("sensor.standalone_uptime").state) == 100


async def test_uptime_unavailable_without_a_record(hass):
    client = _insight_client(health=[health_record("c1", "plex")])
    await _setup_insights(hass, client)
    assert hass.states.get("sensor.plex_uptime").state == "99.5"
    assert hass.states.get("sensor.standalone_uptime").state == "unavailable"


async def test_last_backup_timestamp_and_attrs(hass):
    runs = [
        backup_run(
            "c1", "r3", status="failure", started="2026-12-18T02:00:00Z",
            error="disk full", planName="nightly",
        ),
        backup_run(
            "c1", "r2", started="2026-12-17T02:00:00Z",
            completedAt="2026-12-17T02:05:00Z", planName="nightly", archiveSize=2048,
        ),
        backup_run("c1", "r1", started="2026-12-16T02:00:00Z", completedAt="2026-12-16T02:05:00Z"),
    ]
    await _setup_insights(hass, _insight_client(runs=runs))
    state = hass.states.get("sensor.plex_last_backup")
    assert dt_util.parse_datetime(state.state) == dt_util.parse_datetime("2026-12-17T02:05:00Z")
    # The attributes describe the newest run, which failed.
    assert state.attributes["status"] == "failure"
    assert state.attributes["plan"] == "nightly"
    assert state.attributes["error"] == "disk full"
    assert state.attributes["size"] == 1024
    # A container without a run has no such sensor.
    assert er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{IID}_1_container_standalone_last_backup"
    ) is None


async def test_last_backup_without_a_successful_run_is_unknown(hass):
    runs = [backup_run("c1", "r1", status="failure", error="boom")]
    await _setup_insights(hass, _insight_client(runs=runs))
    state = hass.states.get("sensor.plex_last_backup")
    assert state.state == "unknown"
    assert state.attributes["status"] == "failure"


async def test_last_backup_is_exact_when_mcharbor_gives_the_completion_time(hass):
    runs = [
        backup_run("c1", "r1", started="2026-12-17T02:00:00Z", completedAt="2026-12-17T02:05:00Z")
    ]
    await _setup_insights(hass, _insight_client(runs=runs))
    state = hass.states.get("sensor.plex_last_backup")
    assert dt_util.parse_datetime(state.state) == dt_util.parse_datetime("2026-12-17T02:05:00Z")
    assert state.attributes["estimated"] is False


async def test_last_backup_says_when_it_is_the_start_time(hass):
    runs = [backup_run("c1", "r1", started="2026-12-17T02:00:00Z", completedAt=None)]
    await _setup_insights(hass, _insight_client(runs=runs))
    state = hass.states.get("sensor.plex_last_backup")
    assert dt_util.parse_datetime(state.state) == dt_util.parse_datetime("2026-12-17T02:00:00Z")
    assert state.attributes["estimated"] is True


async def test_backups_poll_only_while_a_backup_entity_is_enabled(hass):
    runs = [backup_run("c1", "r1")]
    entry = await _setup_insights(hass, _insight_client(runs=runs))
    backups = entry.runtime_data.backups["1"]
    assert backups._listeners
    registry = er.async_get(hass)
    ids = ["sensor.plex_last_backup", "sensor.local_failed_backups"]

    for entity_id in ids:
        registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    assert not backups._listeners

    registry.async_update_entity(ids[1], disabled_by=None)
    await hass.async_block_till_done()
    assert backups._listeners


async def test_new_last_backup_is_found_when_a_backup_entity_is_enabled_again(hass):
    client = _insight_client(runs=[backup_run("c1", "r1")])
    entry = await _setup_insights(hass, client)
    registry = er.async_get(hass)
    ids = ["sensor.plex_last_backup", "sensor.local_failed_backups"]
    for entity_id in ids:
        registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    calls = client.get_backup_runs.await_count

    # A first run for another container, while nothing polls: not fetched.
    client.get_backup_runs.return_value = [backup_run("c1", "r1"), backup_run("c2", "r2")]
    await entry.runtime_data.environments["1"].async_refresh()
    await hass.async_block_till_done()
    assert client.get_backup_runs.await_count == calls

    # Enabling one backup entity fetches the runs at once and finds the new one.
    registry.async_update_entity(ids[1], disabled_by=None)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert client.get_backup_runs.await_count == calls + 1
    assert registry.async_get_entity_id(
        "sensor", DOMAIN, f"{IID}_1_container_standalone_last_backup"
    ) is not None


async def test_last_backup_appears_when_the_first_run_arrives(hass, freezer):
    client = _insight_client()
    entry = await _setup_insights(hass, client)
    assert hass.states.get("sensor.plex_last_backup") is None
    client.get_backup_runs.return_value = [backup_run("c1")]
    await entry.runtime_data.backups["1"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.plex_last_backup") is not None


async def test_failed_backups_24h_count(hass, freezer):
    freezer.move_to("2026-12-18T12:00:00Z")
    runs = [
        backup_run("c1", "r1", status="failure", started="2026-12-18T02:00:00Z"),
        backup_run("c2", "r2", status="failed", started="2026-12-17T13:00:00Z"),
        backup_run("c1", "r3", status="failure", started="2026-12-17T11:00:00Z"),  # too old
        backup_run("c1", "r4", status="success", started="2026-12-18T03:00:00Z"),
        backup_run(
            "c1", "r5", status="failure", started="2026-12-18T04:00:00Z", operation="restore"
        ),
    ]
    await _setup_insights(hass, _insight_client(runs=runs))
    assert hass.states.get("sensor.local_failed_backups").state == "2"


async def test_failed_backups_zero_without_runs(hass):
    await _setup_insights(hass, _insight_client())
    assert hass.states.get("sensor.local_failed_backups").state == "0"


async def test_no_backup_entities_without_permission(hass):
    client = _insight_client(runs=[backup_run("c1")])
    await _setup_insights(hass, client, perms=NARROW)
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("sensor", DOMAIN, f"{IID}_1_failed_backups") is None
    assert registry.async_get_entity_id(
        "sensor", DOMAIN, f"{IID}_1_container_plex_last_backup"
    ) is None
    client.get_backup_runs.assert_not_called()
    # Health is separate and stays.
    assert hass.states.get("sensor.plex_uptime") is not None


async def test_feature_off_creates_no_entities(hass):
    client = _insight_client(runs=[backup_run("c1")])
    entry = await _setup_insights(
        hass, client, **{CONF_FEATURES: {"health": False, "backups": False}}
    )
    assert entry.runtime_data.health == {} and entry.runtime_data.backups == {}
    created = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    suffixes = ("_health", "_uptime", "_last_backup", "_failed_backups")
    assert not [e for e in created if e.unique_id.endswith(suffixes)]
    for entity_id in (
        "sensor.plex_health",
        "sensor.plex_uptime",
        "sensor.plex_last_backup",
        "sensor.local_failed_backups",
    ):
        assert hass.states.get(entity_id) is None


async def test_unavailable_after_the_feature_endpoint_refuses(hass):
    client = _insight_client(runs=[backup_run("c1")])
    entry = await _setup_insights(hass, client)
    assert hass.states.get("sensor.plex_uptime").state == "99.5"
    # The key was edited in McHarbor: the coordinator stops and the sensors say so.
    coordinator = entry.runtime_data.health["1"]
    coordinator._stop(McHarborPermissionError())
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.plex_uptime").state == "unavailable"


async def test_filters_apply_to_container_sensors(hass):
    containers = [
        container("plex", stack="media", cid="c1", status="Up (healthy)"),
        container("redis", stack="other", cid="c3", status="Up (healthy)"),
        container("standalone", stack=None, cid="c2"),
    ]
    client = _insight_client(
        containers=containers,
        runs=[backup_run("c1"), backup_run("c3", "r9"), backup_run("c2", "r8")],
        health=[
            health_record("c1", "plex"),
            health_record("c3", "redis"),
            health_record("c2", "standalone"),
        ],
    )
    client.get_stacks.return_value = [stack("media"), stack("other")]
    entry = await _setup_insights(hass, client, stacks=["media"])
    registry = er.async_get(hass)
    mine = {
        e.unique_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.unique_id.endswith(("_health", "_uptime", "_last_backup"))
    }
    assert mine == {
        f"{IID}_1_container_plex_health",
        f"{IID}_1_container_plex_uptime",
        f"{IID}_1_container_plex_last_backup",
    }
    # Environment entities are never filtered.
    assert hass.states.get("sensor.local_failed_backups") is not None
