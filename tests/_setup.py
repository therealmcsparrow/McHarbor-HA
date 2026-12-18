"""Helpers to set up the integration with a mocked client."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mcharbor.api.client import McHarborClient
from custom_components.mcharbor.api.models import (
    BackupRun,
    Container,
    ContainerStats,
    Environment,
    HealthRecord,
    HostDisk,
    HostInfo,
    Permissions,
    Stack,
)
from custom_components.mcharbor.config_flow import ValidationResult
from custom_components.mcharbor.const import (
    CONF_API_KEY,
    CONF_ENVIRONMENTS,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from custom_components.mcharbor.policy import Verdict

IID = "inst-1"
PROJECT = "com.docker.compose.project"
NARROW = Permissions(
    permissions=frozenset({"environments.view", "containers.view", "stacks.view", "events.view"}),
    wildcard=False,
    environments={},
)
API_KEY = "secret-key-123"


def env(env_id="1", name="Local", agent_status=None, active=True) -> Environment:
    return Environment(id=env_id, name=name, is_active=active, agent_status=agent_status)


def container(
    name, state="running", stack="media", status=None, cid=None, image="img", protected=False
) -> Container:
    return Container(
        id=cid or f"id-{name}",
        name=name,
        image=image,
        state=state,
        status=status or ("Up 2 hours" if state == "running" else "Exited (0)"),
        labels={PROJECT: stack} if stack else {},
        stack_name=stack,
        protected=protected,
    )


HOST_INFO = HostInfo(
    cpu_percent=12.34,
    mem_percent=45.6,
    mem_used=4 * 1024**3,
    mem_total=16 * 1024**3,
    cpus=8,
    load1=0.5,
    load5=0.75,
    load15=1.0,
    docker_version="27.3.1",
    os="Debian GNU/Linux 12 (bookworm)",
    architecture="x86_64",
    kernel_version="6.1.0-28-amd64",
    hostname="nas",
    uptime=3600,
)
HOST_DISK = HostDisk(
    state="ok", path="/", used=200 * 1024**3, total=500 * 1024**3, percent=40.0
)


def stack(name="media", status="running") -> Stack:
    return Stack(
        id=name,
        name=name,
        environment_id="1",
        status=status,
        type="compose",
        services=(),
        protected=False,
    )


def make_client(envs=None, containers=None, stacks=None) -> AsyncMock:
    client = AsyncMock(spec=McHarborClient)
    client.get_environments.return_value = envs if envs is not None else [env()]
    client.get_containers.return_value = (
        containers
        if containers is not None
        else [container("plex"), container("standalone", stack=None)]
    )
    client.get_stacks.return_value = stacks if stacks is not None else [stack()]
    client.get_my_approvals.return_value = []
    client.get_approvals.return_value = []
    client.get_health_summary.return_value = []
    client.get_backup_runs.return_value = []
    client.get_maintenance.return_value = []
    client.get_maintenance_windows.return_value = []
    client.get_host_info.return_value = HOST_INFO
    client.get_host_disk.return_value = HOST_DISK
    client.get_container_stats.return_value = {
        "id-plex": ContainerStats(id="id-plex", cpu_percent=12.5, mem_percent=33.0),
    }
    return client


def health_record(cid, name, uptime=99.5, observed_days=5, **extra) -> HealthRecord:
    return HealthRecord.from_api(
        {
            "containerId": cid,
            "containerName": name,
            "uptimePercent": uptime,
            "downtimeMinutes": 42.5,
            "outages": 2,
            "lastFailureAt": "2026-12-17T03:04:05Z",
            **extra,
        },
        observed_days=observed_days,
    )


def backup_run(cid, run_id="r1", status="success", started="2026-12-17T02:00:00Z", **extra):
    return BackupRun.from_api(
        {
            "id": run_id,
            "operation": "backup",
            "environmentId": "1",
            "containerId": cid,
            "status": status,
            "archiveSize": 1024,
            "startedAt": started,
            "completedAt": started,
            **extra,
        }
    )


def result(envs=None, perms=NARROW, verdict=Verdict.OK, tier="homelab") -> ValidationResult:
    return ValidationResult(
        instance_id=IID,
        version="2026.11.2",
        permissions=perms,
        tier=tier,
        verdict=verdict,
        environments=envs if envs is not None else [env()],
    )


def make_entry(selected=("1",), **options) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=IID,
        data={CONF_URL: "http://mcharbor.local", CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True},
        options={CONF_ENVIRONMENTS: list(selected), **options},
    )


def pre_enable(hass, entry, platform, unique_suffix, object_id) -> None:
    """Pre-register an entity as enabled so the platform adds it on setup."""
    er.async_get(hass).async_get_or_create(
        platform,
        DOMAIN,
        f"{IID}_{unique_suffix}",
        config_entry=entry,
        suggested_object_id=object_id,
        disabled_by=None,
    )


@contextmanager
def patched(client, validation=None, validate_side_effect=None):
    """Patch the client class, validate_connection and the SSE listener."""
    listener = MagicMock()
    listener.start = MagicMock()
    listener.stop = AsyncMock()
    validate = AsyncMock(return_value=validation or result(), side_effect=validate_side_effect)
    with (
        patch("custom_components.mcharbor.McHarborClient", return_value=client) as client_cls,
        patch("custom_components.mcharbor.validate_connection", validate),
        patch("custom_components.mcharbor.EventListener", return_value=listener) as listener_cls,
        patch("custom_components.mcharbor.async_get_clientsession"),
    ):
        yield MagicMock(
            listener=listener, listener_cls=listener_cls, validate=validate, client_cls=client_cls
        )


async def setup(hass, entry, client, **kw):
    """Set up the entry; returns the patch handles (patches end with the call)."""
    entry.add_to_hass(hass)
    with patched(client, **kw) as handles:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return handles
