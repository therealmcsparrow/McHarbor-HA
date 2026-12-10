"""Tests for the per-environment coordinator."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.mcharbor.api.client import McHarborClient
from custom_components.mcharbor.api.errors import (
    McHarborApiError,
    McHarborAuthError,
    McHarborConnectionError,
    McHarborPermissionError,
)
from custom_components.mcharbor.api.models import (
    Container,
    ContainerStats,
    Environment,
    Stack,
)
from custom_components.mcharbor.api.sse import SseEvent
from custom_components.mcharbor.const import (
    DOMAIN,
    FALLBACK_POLL_INTERVAL,
    RESYNC_INTERVAL,
    STACKS_REFETCH_DEBOUNCE,
)
from custom_components.mcharbor.coordinator import (
    EnvironmentCoordinator,
    EnvironmentData,
    HostCoordinator,
)

PROJECT = "com.docker.compose.project"


def _env(env_id="1", agent_status=None, active=True) -> Environment:
    return Environment(id=env_id, name=f"env{env_id}", is_active=active, agent_status=agent_status)


def _container(cid, name, state="running", project="media", status=None) -> Container:
    return Container(
        id=cid,
        name=name,
        image="img",
        state=state,
        status=status or ("Up 2 hours" if state == "running" else "Exited (0)"),
        labels={PROJECT: project} if project else {},
        stack_name=project,
        protected=False,
    )


def _stack(name="media", status="running") -> Stack:
    return Stack(
        id=name,
        name=name,
        environment_id="1",
        status=status,
        type="compose",
        services=(),
        protected=False,
    )


def _client(env=None, containers=None, stacks=None) -> AsyncMock:
    client = AsyncMock(spec=McHarborClient)
    client.get_environments.return_value = [env or _env()]
    client.get_containers.return_value = (
        containers
        if containers is not None
        else [_container("c1", "web"), _container("c2", "db")]
    )
    client.get_stacks.return_value = stacks if stacks is not None else [_stack()]
    client.get_container_stats.return_value = {
        "c1": ContainerStats(id="c1", cpu_percent=1.0, mem_percent=2.0),
        "c2": ContainerStats(id="c2", cpu_percent=3.0, mem_percent=4.0),
    }
    return client


def _coord(hass, client, env=None) -> EnvironmentCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    return EnvironmentCoordinator(hass, entry, client, env or _env())


def _event(action, name="web", cid="c1", project="media") -> SseEvent:
    attrs = {"name": name}
    if project:
        attrs[PROJECT] = project
    return SseEvent(
        "container",
        {"type": "container", "action": action, "actor": {"id": cid, "attributes": attrs}},
    )


async def test_refresh_builds_maps_by_name(hass):
    coord = _coord(hass, _client())
    data = await coord._async_update_data()
    assert isinstance(data, EnvironmentData)
    assert data.environment.id == "1"
    assert set(data.containers) == {"web", "db"}
    assert set(data.stacks) == {"media"}
    assert data.stats == {}
    assert coord.update_interval == FALLBACK_POLL_INTERVAL


async def test_refresh_skips_names_that_only_exist_during_recreate(hass):
    """A recreate's temporary names must not become containers (or devices) of their own."""
    old_id = "0123456789abcdef0123"
    client = _client(
        containers=[
            _container("c1", "web"),
            _container(old_id, "web-old-1765195200"),
            _container("c3", "mcharbor-recreate-0123456789ab-d4mq2"),
            _container(old_id, "0123456789ab_db"),  # Docker Compose v1
            # Docker Compose v2: the replacement carries the replaced container's id
            _container("c5", "0123456789ab_media-web-1"),
            _container("c6", "mcharbor-compose-helper-d4mq2abc"),
        ]
    )
    data = await _coord(hass, client)._async_update_data()
    assert set(data.containers) == {"web"}


@pytest.mark.parametrize("temporary", ["web-old-1765195200", "0123456789ab_web"])
async def test_container_stays_listed_while_it_is_recreated(hass, temporary):
    """Between the rename and the replacement no container has the real name."""
    client = _client()
    coord = _coord(hass, client)
    coord.async_set_updated_data(await coord._async_update_data())
    client.get_containers.return_value = [
        _container("c9", temporary, state="exited"),
        _container("c2", "db"),
    ]
    for _ in range(2):  # an image pull lasts several refreshes
        coord.async_set_updated_data(await coord._async_update_data())
        assert set(coord.data.containers) == {"web", "db"}
        assert coord.data.containers["web"].name == "web"
        assert coord.data.containers["web"].id == "c9"
        assert coord.data.containers["web"].state == "exited"
    # The replacement wins, whatever the order, while the old one is still there.
    client.get_containers.return_value.append(_container("c10", "web"))
    data = await coord._async_update_data()
    assert data.containers["web"].id == "c10"
    await coord.async_shutdown()


async def test_temporary_name_of_an_unknown_container_adds_nothing(hass):
    client = _client(containers=[_container("c9", "left-old-1765195200")])
    data = await _coord(hass, client)._async_update_data()
    assert data.containers == {}


async def test_stats_fetched_only_when_wanted(hass):
    client = _client()
    coord = _coord(hass, client)
    await coord._async_update_data()
    assert client.get_container_stats.await_count == 0

    release = coord.add_stats_consumer()
    other = coord.add_stats_consumer()
    assert coord.stats_wanted
    data = await coord._async_update_data()
    assert client.get_container_stats.await_count == 1
    assert set(data.stats) == {"web", "db"}
    assert data.stats["web"].cpu_percent == 1.0

    release()
    assert coord.stats_wanted
    other()
    other()  # idempotent
    assert not coord.stats_wanted
    await coord._async_update_data()
    assert client.get_container_stats.await_count == 1


async def test_disconnected_environment_raises_update_failed(hass):
    env = _env(agent_status="disconnected")
    coord = _coord(hass, _client(env=env), env)
    with pytest.raises(UpdateFailed):
        await coord._async_update_data()


async def test_missing_environment_raises_update_failed(hass):
    client = _client()
    client.get_environments.return_value = [_env("9")]
    coord = _coord(hass, client)
    with pytest.raises(UpdateFailed):
        await coord._async_update_data()


async def test_offline_env_does_not_affect_other_env(hass):
    c1 = _client(env=_env("1"))
    c2 = _client(env=_env("2"))
    c2.get_containers.side_effect = McHarborConnectionError("boom")
    coord1 = _coord(hass, c1, _env("1"))
    coord2 = _coord(hass, c2, _env("2"))
    await coord1.async_refresh()
    await coord2.async_refresh()
    assert coord1.last_update_success
    assert not coord2.last_update_success


@pytest.mark.parametrize("exc", [McHarborConnectionError("x"), McHarborApiError("x", 500)])
@pytest.mark.parametrize("method", ["get_environments", "get_containers"])
async def test_errors_raise_update_failed(hass, exc, method):
    client = _client()
    getattr(client, method).side_effect = exc
    coord = _coord(hass, client)
    with pytest.raises(UpdateFailed):
        await coord._async_update_data()


@pytest.mark.parametrize("exc", [McHarborConnectionError("x"), McHarborApiError("x", 500)])
async def test_stacks_failure_keeps_previous_stacks(hass, exc, caplog):
    client = _client()
    coord = _coord(hass, client)
    coord.data = await coord._async_update_data()
    client.get_stacks.side_effect = exc
    data = await coord._async_update_data()
    assert set(data.stacks) == {"media"}
    assert set(data.containers) == {"web", "db"}
    assert type(exc).__name__ in caplog.text

    fresh = _coord(hass, client)
    assert (await fresh._async_update_data()).stacks == {}


async def test_auth_error_from_stacks_raises_auth_failed(hass):
    client = _client()
    client.get_stacks.side_effect = McHarborAuthError("nope")
    coord = _coord(hass, client)
    with pytest.raises(ConfigEntryAuthFailed):
        await coord._async_update_data()


async def test_auth_error_raises_config_entry_auth_failed(hass):
    client = _client()
    client.get_environments.side_effect = McHarborAuthError("nope")
    coord = _coord(hass, client)
    with pytest.raises(ConfigEntryAuthFailed):
        await coord._async_update_data()


async def test_apply_container_event_patches_state_and_stack_status(hass):
    coord = _coord(hass, _client())
    coord.async_set_updated_data(await coord._async_update_data())
    before = coord.data

    coord.apply_container_event(_event("stop"))

    assert coord.data is not before
    assert coord.data.containers["web"].state == "exited"
    assert coord.data.containers["db"].state == "running"
    assert coord.data.stacks["media"].status == "partial"
    # previous snapshot untouched
    assert before.containers["web"].state == "running"
    assert before.stacks["media"].status == "running"

    coord.apply_container_event(_event("die", name="db", cid="c2"))
    assert coord.data.stacks["media"].status == "stopped"
    coord.apply_container_event(_event("start"))
    assert coord.data.containers["web"].state == "running"
    assert coord.data.stacks["media"].status == "partial"


async def test_apply_event_matches_by_id_fallback_and_pause(hass):
    coord = _coord(hass, _client())
    coord.async_set_updated_data(await coord._async_update_data())
    ev = SseEvent(
        "container",
        {"type": "container", "action": "pause", "actor": {"id": "c1", "attributes": {}}},
    )
    coord.apply_container_event(ev)
    assert coord.data.containers["web"].state == "paused"


async def test_health_status_event_updates_health_keeps_state(hass):
    client = _client(
        containers=[_container("c1", "web", status="Up 2 hours (healthy)"), _container("c2", "db")]
    )
    coord = _coord(hass, client)
    coord.async_set_updated_data(await coord._async_update_data())
    coord.apply_container_event(_event("health_status: unhealthy"))
    web = coord.data.containers["web"]
    assert web.state == "running"
    assert web.health == "unhealthy"
    coord.apply_container_event(_event("health_status: healthy", name="db", cid="c2"))
    assert coord.data.containers["db"].health == "healthy"


async def test_event_for_unknown_container_is_ignored(hass):
    coord = _coord(hass, _client())
    data = await coord._async_update_data()
    coord.async_set_updated_data(data)
    calls = []
    coord.async_set_updated_data = lambda d: calls.append(d)
    coord.apply_container_event(_event("stop", name="ghost", cid="zz"))
    assert calls == []
    assert coord.data is data


async def test_event_without_data_is_ignored(hass):
    coord = _coord(hass, _client())
    coord.apply_container_event(_event("stop"))  # no data yet
    assert coord.data is None


@pytest.mark.parametrize("action", ["create", "destroy", "rename"])
async def test_create_destroy_request_refresh(hass, action):
    coord = _coord(hass, _client())
    coord.async_set_updated_data(await coord._async_update_data())
    coord.async_request_refresh = AsyncMock()
    coord.apply_container_event(_event(action, name="new", cid="zz"))
    await hass.async_block_till_done()
    coord.async_request_refresh.assert_awaited_once()


async def test_interval_switches_with_stream(hass):
    coord = _coord(hass, _client())
    assert coord.update_interval == FALLBACK_POLL_INTERVAL
    assert not coord.stream_connected
    coord.set_stream_connected(True)
    assert coord.stream_connected
    assert coord.update_interval == RESYNC_INTERVAL
    coord.set_stream_connected(False)
    assert not coord.stream_connected
    assert coord.update_interval == FALLBACK_POLL_INTERVAL
    await coord.async_shutdown()


async def test_stacks_refresh_debounced(hass, freezer):
    client = _client()
    coord = _coord(hass, client)
    coord.async_set_updated_data(await coord._async_update_data())
    client.get_stacks.reset_mock()
    client.get_stacks.return_value = [_stack(status="stopped")]

    for _ in range(3):
        await coord.async_request_stacks_refresh()
    assert client.get_stacks.await_count == 0

    freezer.tick(timedelta(seconds=STACKS_REFETCH_DEBOUNCE + 0.5))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    assert client.get_stacks.await_count == 1
    assert coord.data.stacks["media"].status == "stopped"
    await coord.async_shutdown()


async def test_stacks_refresh_failure_keeps_data_and_logs_class_only(hass, freezer, caplog):
    client = _client()
    coord = _coord(hass, client)
    data = await coord._async_update_data()
    coord.async_set_updated_data(data)
    client.get_stacks.side_effect = McHarborConnectionError("secret-key-123")

    await coord.async_request_stacks_refresh()
    freezer.tick(timedelta(seconds=STACKS_REFETCH_DEBOUNCE + 0.5))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    assert coord.data is data
    assert "McHarborConnectionError" in caplog.text
    assert "secret-key-123" not in caplog.text
    await coord.async_shutdown()


async def test_events_do_not_starve_scheduled_refresh(hass, freezer):
    client = _client()
    coord = _coord(hass, client)
    await coord.async_refresh()
    coord.async_add_listener(lambda: None)
    base = client.get_environments.await_count
    # Events arrive every 20 s, more often than the 30 s fallback interval.
    for i in range(3):
        freezer.tick(timedelta(seconds=20))
        coord.apply_container_event(_event("stop" if i % 2 == 0 else "start"))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    assert client.get_environments.await_count > base
    await coord.async_shutdown()


async def test_disconnect_requests_refresh_connect_does_not(hass):
    coord = _coord(hass, _client())
    coord.async_request_refresh = AsyncMock()
    coord.set_stream_connected(False)  # unchanged
    coord.set_stream_connected(True)
    await hass.async_block_till_done()
    coord.async_request_refresh.assert_not_awaited()
    coord.set_stream_connected(True)  # unchanged
    coord.set_stream_connected(False)
    await hass.async_block_till_done()
    coord.async_request_refresh.assert_awaited_once()
    assert coord.update_interval == FALLBACK_POLL_INTERVAL


async def test_permission_error_on_stacks_keeps_previous_stacks(hass):
    client = _client()
    coord = _coord(hass, client)
    coord.data = await coord._async_update_data()
    client.get_stacks.side_effect = McHarborPermissionError()
    data = await coord._async_update_data()
    assert set(data.stacks) == {"media"}


@pytest.mark.parametrize("method", ["get_environments", "get_containers"])
async def test_permission_error_elsewhere_raises_update_failed(hass, method):
    client = _client()
    getattr(client, method).side_effect = McHarborPermissionError()
    coord = _coord(hass, client)
    with pytest.raises(UpdateFailed) as exc:
        await coord._async_update_data()
    assert "McHarborPermissionError" in str(exc.value)
    assert exc.value.__cause__ is None


async def test_stacks_failure_warns_once_then_debug_and_resets(hass, caplog):
    client = _client()
    coord = _coord(hass, client)
    coord.data = await coord._async_update_data()
    caplog.set_level("DEBUG", logger="custom_components.mcharbor.coordinator")
    client.get_stacks.side_effect = McHarborPermissionError()

    def warnings():
        return [r for r in caplog.records if r.levelname == "WARNING"]

    await coord._async_update_data()
    await coord._async_update_data()
    assert len(warnings()) == 1
    assert any(r.levelname == "DEBUG" and "Stacks" in r.message for r in caplog.records)

    client.get_stacks.side_effect = None
    await coord._async_update_data()
    client.get_stacks.side_effect = McHarborPermissionError()
    await coord._async_update_data()
    assert len(warnings()) == 2


async def test_stacks_refetch_tolerates_permission_error(hass, freezer):
    client = _client()
    coord = _coord(hass, client)
    data = await coord._async_update_data()
    coord.async_set_updated_data(data)
    client.get_stacks.side_effect = McHarborPermissionError()
    await coord.async_request_stacks_refresh()
    freezer.tick(timedelta(seconds=STACKS_REFETCH_DEBOUNCE + 0.5))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert coord.data is data
    await coord.async_shutdown()


async def _tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


async def test_listener_path_does_not_starve_resync(hass, freezer):
    """The listener patches, then requests a stacks refetch, on every event (R-1)."""
    client = _client()
    coord = _coord(hass, client)
    await coord.async_refresh()
    coord.set_stream_connected(True)
    coord.async_add_listener(lambda: None)
    base = client.get_environments.await_count
    for i in range(12):  # one event a minute for 12 minutes, more than RESYNC_INTERVAL
        coord.apply_container_event(_event("stop" if i % 2 == 0 else "start"))
        await coord.async_request_stacks_refresh()
        await _tick(hass, freezer, STACKS_REFETCH_DEBOUNCE + 0.5)
        await _tick(hass, freezer, 60 - STACKS_REFETCH_DEBOUNCE - 0.5)
    assert client.get_stacks.await_count > 5  # the refetches really ran
    assert client.get_environments.await_count - base >= 2
    await coord.async_shutdown()


async def test_stacks_refetch_does_not_revive_failed_env(hass, freezer):
    """A refetch must not mark an environment with a failed refresh as available (R-2)."""
    client = _client()
    coord = _coord(hass, client)
    await coord.async_refresh()
    client.get_containers.side_effect = McHarborConnectionError("x")
    await coord.async_refresh()
    assert not coord.last_update_success
    client.get_stacks.reset_mock()
    await coord.async_request_stacks_refresh()
    await _tick(hass, freezer, STACKS_REFETCH_DEBOUNCE + 0.5)
    assert not coord.last_update_success
    client.get_stacks.assert_not_awaited()
    await coord.async_shutdown()


async def test_stacks_refetch_updates_stacks_when_healthy(hass, freezer):
    client = _client()
    coord = _coord(hass, client)
    await coord.async_refresh()
    client.get_stacks.return_value = [_stack(status="exited")]
    await coord.async_request_stacks_refresh()
    await _tick(hass, freezer, STACKS_REFETCH_DEBOUNCE + 0.5)
    assert coord.data.stacks["media"].status == "exited"
    assert coord.last_update_success
    await coord.async_shutdown()


async def test_event_during_full_refresh_is_not_lost(hass, freezer):
    """A patch applied while a full refresh is in flight survives it (R-3)."""
    client = _client()
    coord = _coord(hass, client)
    await coord.async_refresh()
    gate = asyncio.Event()
    entered = asyncio.Event()
    stacks = client.get_stacks.return_value

    async def slow_stacks(env_id):
        entered.set()
        await gate.wait()
        return stacks

    client.get_stacks.side_effect = slow_stacks
    task = hass.async_create_task(coord.async_refresh())
    await entered.wait()
    coord.apply_container_event(_event("stop"))  # the in-flight fetch saw "running"
    gate.set()
    await task
    assert coord.data.containers["web"].state == "running"  # stale list assigned
    # The correction is one debounced follow-up refresh, which reads the server again.
    client.get_stacks.side_effect = None
    client.get_containers.return_value = [
        _container("c1", "web", state="exited"),
        _container("c2", "db"),
    ]
    await _tick(hass, freezer, STACKS_REFETCH_DEBOUNCE + 0.5)
    assert coord.data.containers["web"].state == "exited"
    await coord.async_shutdown()


async def test_follow_up_refresh_is_single_not_a_loop(hass, freezer):
    client = _client()
    coord = _coord(hass, client)
    await coord.async_refresh()
    gate = asyncio.Event()
    entered = asyncio.Event()
    stacks = client.get_stacks.return_value

    async def slow_stacks(env_id):
        entered.set()
        await gate.wait()
        return stacks

    client.get_stacks.side_effect = slow_stacks
    task = hass.async_create_task(coord.async_refresh())
    await entered.wait()
    coord.apply_container_event(_event("stop"))
    gate.set()
    await task
    client.get_stacks.side_effect = None
    base = client.get_environments.await_count
    await _tick(hass, freezer, STACKS_REFETCH_DEBOUNCE + 0.5)
    await _tick(hass, freezer, STACKS_REFETCH_DEBOUNCE + 0.5)
    assert client.get_environments.await_count == base + 1
    await coord.async_shutdown()


# ---- host coordinator --------------------------------------------------------


def _host(hass, client) -> HostCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    return HostCoordinator(hass, entry, client, "1")


async def test_host_refresh_reads_info_and_disk(hass):
    from tests._setup import HOST_DISK, HOST_INFO, make_client

    client = make_client()
    data = await _host(hass, client)._async_update_data()
    assert data.info == HOST_INFO and data.disk == HOST_DISK
    client.get_host_info.assert_awaited_once_with("1")
    client.get_host_disk.assert_awaited_once_with("1")


async def test_host_disk_failure_leaves_disk_none(hass):
    from tests._setup import HOST_INFO, make_client

    client = make_client()
    client.get_host_disk.side_effect = McHarborApiError("not found", 404)
    data = await _host(hass, client)._async_update_data()
    assert data.info == HOST_INFO and data.disk is None


async def test_host_info_failure_fails_the_refresh(hass):
    from tests._setup import make_client

    client = make_client()
    client.get_host_info.side_effect = McHarborConnectionError("down")
    with pytest.raises(UpdateFailed):
        await _host(hass, client)._async_update_data()


async def test_host_auth_failure_starts_reauth(hass):
    from tests._setup import make_client

    client = make_client()
    client.get_host_info.side_effect = McHarborAuthError("no")
    with pytest.raises(ConfigEntryAuthFailed):
        await _host(hass, client)._async_update_data()
