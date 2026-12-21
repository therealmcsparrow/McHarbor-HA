"""Sensors: environment, stack and container state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import McHarborConfigEntry
from .alerts import AlertsCoordinator
from .api.models import AlertEvent, BackupRun, Container, HealthRecord, Stack
from .backups import (
    OPERATION_BACKUP,
    STATUS_FAILED,
    STATUS_SUCCESS,
    BackupsCoordinator,
    runs_of,
)
from .coordinator import EnvironmentCoordinator, EnvironmentData, HostCoordinator, HostData
from .entity import (
    McHarborEntity,
    apply_assist,
    container_device,
    environment_device,
    track_new_objects,
)
from .features import entity_features, scoped_permissions
from .filters import Selection, follows_container
from .insights import HealthCoordinator

PARALLEL_UPDATES = 0

_EPOCH = datetime.fromtimestamp(0, tz=UTC)
HEALTH_STATES = ["healthy", "unhealthy", "starting", "none"]
STACK_STATUSES = ["running", "partial", "stopped", "unknown"]
CONTAINER_STATES = [
    "created",
    "running",
    "paused",
    "restarting",
    "removing",
    "exited",
    "dead",
    "unknown",
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    for env_id, coordinator in data.environments.items():
        device = environment_device(data, data.environment_info[env_id])
        async_add_entities(
            EnvironmentCountSensor(coordinator, device, description)
            for description in COUNT_SENSORS
        )
        enabled = entity_features(scoped_permissions(data.permissions, env_id), entry.options)
        if "host" in enabled and (host := data.hosts.get(env_id)) is not None:
            async_add_entities(HostSensor(host, device, desc) for desc in HOST_SENSORS)
            async_add_entities([HostLastBootSensor(host, device)])
        if "alerts" in enabled and data.alerts is not None:
            async_add_entities(
                [
                    FiringAlertsSensor(
                        data.alerts,
                        environment_device(data, data.environment_info[env_id]),
                        env_id,
                    )
                ]
            )
        backups = data.backups.get(env_id)
        if "backups" in enabled and backups is not None:
            async_add_entities([FailedBackupsSensor(backups, device)])
            entry.async_on_unload(
                _track_backups(entry, env_id, coordinator, backups, async_add_entities)
            )
        health = data.health.get(env_id) if "health" in enabled else None
        entry.async_on_unload(
            _track_environment(hass, entry, env_id, coordinator, async_add_entities, health)
        )


def _track_environment(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    env_id: str,
    coordinator: EnvironmentCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    health: HealthCoordinator | None = None,
) -> Callable[[], None]:
    # A function of its own so the factories bind this environment's coordinator.
    def stack_entities(device: DeviceInfo, stack: Stack) -> list[McHarborEntity]:
        return [StackStatusSensor(coordinator, device, stack.name)]

    def container_entities(device: DeviceInfo, container: Container) -> list[McHarborEntity]:
        entities: list[McHarborEntity] = [
            ContainerStateSensor(coordinator, device, container.name),
            ContainerStatsSensor(coordinator, device, container.name, "cpu"),
            ContainerStatsSensor(coordinator, device, container.name, "memory"),
        ]
        if health is not None:
            entities += [
                ContainerHealthSensor(coordinator, device, container.name),
                ContainerUptimeSensor(coordinator, device, container.name, health),
            ]
        return entities

    return track_new_objects(
        hass,
        entry,
        entry.runtime_data,
        env_id,
        coordinator,
        async_add_entities,
        stack_entities=stack_entities,
        container_entities=container_entities,
    )


@callback
def _is_sensor_event(event_data: Any) -> bool:
    return str(event_data.get("entity_id", "")).startswith("sensor.")


def _track_backups(
    entry: McHarborConfigEntry,
    env_id: str,
    coordinator: EnvironmentCoordinator,
    backups: BackupsCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> Callable[[], None]:
    """Add a last-backup sensor for each followed container once it has a run.

    Runs arrive after setup (and a first backup can come at any time), so this looks again
    whenever the runs or the containers change. It listens to the backups coordinator, which
    also keeps that coordinator polling while no container has a run yet.
    """
    data = entry.runtime_data
    selection = Selection.from_options(entry.options)
    seen: set[str] = set()

    @callback
    def _add_new() -> None:
        snapshot = coordinator.data
        if snapshot is None or not backups.data:
            return
        new: list[McHarborEntity] = []
        for name, container in snapshot.containers.items():
            if name in seen or not follows_container(selection, container):
                continue
            if not runs_of(backups.data, container):
                continue
            seen.add(name)
            device = container_device(data, env_id, container)
            new.append(LastBackupSensor(coordinator, device, name, backups))
        if new:
            async_add_entities(new)

    # This listener is what keeps the backups coordinator polling while no container has a
    # run yet, so it is held only while some backup entity of this environment is enabled.
    # An entity that is disabled does not listen; with all of them disabled nothing would.
    # Then nothing is fetched, so a new container's Last backup is not found either; when
    # one backup entity is enabled again the runs are fetched at once, and it is.
    registry = er.async_get(backups.hass)
    prefix = f"{data.instance_id}_{env_id}_"
    undo_backups: Callable[[], None] | None = None

    def _backup_entity_enabled() -> bool:
        """False only when this environment's backup entities exist and are all disabled."""
        found = [
            e
            for e in er.async_entries_for_config_entry(registry, entry.entry_id)
            if e.domain == "sensor"
            and e.unique_id.startswith(prefix)
            and (
                e.unique_id == f"{prefix}failed_backups"
                or (
                    e.unique_id.startswith(f"{prefix}container_")
                    and e.unique_id.endswith("_last_backup")
                )
            )
        ]
        return not found or any(e.disabled_by is None for e in found)

    @callback
    def _sync(_event: Any = None) -> None:
        nonlocal undo_backups
        wanted = _backup_entity_enabled()
        if wanted and undo_backups is None:
            undo_backups = backups.async_add_listener(_add_new)
            if _event is not None:  # resumed: catch up on the runs missed meanwhile
                entry.async_create_background_task(
                    backups.hass,
                    backups.async_request_refresh(),
                    f"{entry.entry_id}_{env_id}_backups_resume",
                )
        elif not wanted and undo_backups is not None:
            undo_backups()
            undo_backups = None

    _add_new()
    _sync()
    unsubscribe = [
        coordinator.async_add_listener(_add_new),
        backups.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            _sync,
            event_filter=_is_sensor_event,
        ),
    ]

    def _stop() -> None:
        for undo in unsubscribe:
            undo()
        if undo_backups is not None:
            undo_backups()

    return _stop


STOPPED_STATES = frozenset({"created", "exited", "dead"})


@dataclass(frozen=True, kw_only=True)
class CountSensorDescription(SensorEntityDescription):
    count: Callable[[EnvironmentData], int]


COUNT_SENSORS: tuple[CountSensorDescription, ...] = (
    CountSensorDescription(
        key="containers_running",
        state_class=SensorStateClass.MEASUREMENT,
        count=lambda d: sum(1 for c in d.containers.values() if c.state == "running"),
    ),
    CountSensorDescription(
        key="containers_stopped",
        state_class=SensorStateClass.MEASUREMENT,
        count=lambda d: sum(1 for c in d.containers.values() if c.state in STOPPED_STATES),
    ),
    CountSensorDescription(
        key="containers_paused",
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        count=lambda d: sum(1 for c in d.containers.values() if c.state == "paused"),
    ),
    CountSensorDescription(
        key="containers_total",
        state_class=SensorStateClass.MEASUREMENT,
        count=lambda d: len(d.containers),
    ),
    CountSensorDescription(
        key="stacks_total",
        state_class=SensorStateClass.MEASUREMENT,
        count=lambda d: len(d.stacks),
    ),
)


class EnvironmentCountSensor(McHarborEntity, SensorEntity):
    """A count over the containers or stacks of one environment."""

    entity_description: CountSensorDescription

    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        description: CountSensorDescription,
    ) -> None:
        super().__init__(coordinator, device, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None

    @property
    def native_value(self) -> int | None:
        data = self.coordinator.data
        return None if data is None else self.entity_description.count(data)


@dataclass(frozen=True, kw_only=True)
class HostSensorDescription(SensorEntityDescription):
    value: Callable[[HostData], float | int | str | None]
    attributes: Callable[[HostData], dict[str, Any]] | None = None


def _disk_value(d: HostData, pick: Callable[..., float | int | None]) -> float | int | None:
    return pick(d.disk) if d.disk is not None and d.disk.known else None


HOST_SENSORS: tuple[HostSensorDescription, ...] = (
    HostSensorDescription(
        key="host_cpu",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value=lambda d: d.info.cpu_percent,
    ),
    HostSensorDescription(
        key="host_memory",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value=lambda d: d.info.mem_percent,
    ),
    HostSensorDescription(
        key="host_memory_used",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value=lambda d: d.info.mem_used,
        attributes=lambda d: {"total": d.info.mem_total},
    ),
    HostSensorDescription(
        key="host_load_1",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value=lambda d: d.info.load1,
    ),
    HostSensorDescription(
        key="host_load_5",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value=lambda d: d.info.load5,
    ),
    HostSensorDescription(
        key="host_load_15",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value=lambda d: d.info.load15,
    ),
    HostSensorDescription(
        key="host_disk",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value=lambda d: _disk_value(d, lambda disk: disk.percent),
        attributes=lambda d: {"path": d.disk.path if d.disk is not None else None},
    ),
    HostSensorDescription(
        key="host_disk_used",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
        value=lambda d: _disk_value(d, lambda disk: disk.used),
        attributes=lambda d: {"total": d.disk.total if d.disk is not None else None},
    ),
    HostSensorDescription(
        key="docker_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda d: d.info.docker_version,
    ),
    HostSensorDescription(
        key="operating_system",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda d: d.info.os,
        attributes=lambda d: {
            "kernel": d.info.kernel_version,
            "architecture": d.info.architecture,
            "hostname": d.info.hostname,
            "cpus": d.info.cpus,
        },
    ),
)


class _HostEntity(CoordinatorEntity[HostCoordinator], SensorEntity):
    """A sensor of an environment's Docker host, on the environment device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HostCoordinator, device: DeviceInfo, key: str) -> None:
        super().__init__(coordinator)
        apply_assist(self, coordinator.config_entry.options)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_{key}"
        self._attr_translation_key = key


class HostSensor(_HostEntity):
    entity_description: HostSensorDescription

    def __init__(
        self, coordinator: HostCoordinator, device: DeviceInfo, description: HostSensorDescription
    ) -> None:
        super().__init__(coordinator, device, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return (
            super().available
            and data is not None
            and self.entity_description.value(data) is not None
        )

    @property
    def native_value(self) -> float | int | str | None:
        data = self.coordinator.data
        return None if data is None else self.entity_description.value(data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        if data is None or self.entity_description.attributes is None:
            return None
        return self.entity_description.attributes(data)


# Uptime is read a few seconds apart each poll; a boot time that moves less than this
# is the same boot, so the state does not change on every poll.
_BOOT_JITTER = timedelta(minutes=1)


class HostLastBootSensor(_HostEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: HostCoordinator, device: DeviceInfo) -> None:
        super().__init__(coordinator, device, "last_boot")
        self._boot: datetime | None = None

    def _current_boot(self) -> datetime | None:
        data = self.coordinator.data
        if data is None or data.info.uptime is None:
            return None
        boot = (dt_util.utcnow() - timedelta(seconds=data.info.uptime)).replace(microsecond=0)
        if self._boot is None or abs(boot - self._boot) > _BOOT_JITTER:
            self._boot = boot
        return self._boot

    @property
    def available(self) -> bool:
        return super().available and self._current_boot() is not None

    @property
    def native_value(self) -> datetime | None:
        return self._current_boot()


class FiringAlertsSensor(CoordinatorEntity[AlertsCoordinator], SensorEntity):
    """Number of firing alerts of one environment (instance-level alerts count nowhere)."""

    _attr_has_entity_name = True
    _attr_translation_key = "firing_alerts"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: AlertsCoordinator, device: DeviceInfo, env_id: str) -> None:
        super().__init__(coordinator)
        apply_assist(self, coordinator.config_entry.options)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_firing_alerts"
        self._env_id = env_id

    def _mine(self) -> list[AlertEvent]:
        data = self.coordinator.data or {}
        return [a for a in data.values() if a.environment_id == self._env_id]

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None

    @property
    def native_value(self) -> int:
        return len(self._mine())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "alerts": [
                {
                    "name": a.alert_name,
                    "severity": a.severity,
                    "subject": a.subject_name,
                    "message": a.message,
                }
                for a in self._mine()
            ]
        }


_BACKUP_WINDOW = timedelta(hours=24)


class FailedBackupsSensor(CoordinatorEntity[BackupsCoordinator], SensorEntity):
    """Backup runs of one environment that failed in the last 24 hours."""

    _attr_has_entity_name = True
    _attr_translation_key = "failed_backups"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: BackupsCoordinator, device: DeviceInfo) -> None:
        super().__init__(coordinator)
        apply_assist(self, coordinator.config_entry.options)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_failed_backups"

    @property
    def available(self) -> bool:
        return (
            super().available and self.coordinator.data is not None and not self.coordinator.stopped
        )

    @property
    def native_value(self) -> int:
        since = dt_util.utcnow() - _BACKUP_WINDOW
        return sum(
            1
            for run in self.coordinator.data or []
            if run.operation == OPERATION_BACKUP
            and run.status in STATUS_FAILED
            and (when := run.started_at or run.completed_at) is not None
            and when >= since
        )


class StackStatusSensor(McHarborEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STACK_STATUSES

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, stack_name: str
    ) -> None:
        super().__init__(coordinator, device, "status")
        self._stack_name = stack_name

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return super().available and data is not None and self._stack_name in data.stacks

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data
        if data is None or self._stack_name not in data.stacks:
            return None
        status = data.stacks[self._stack_name].status
        return status if status in STACK_STATUSES else "unknown"


class _ContainerEntity(McHarborEntity, SensorEntity):
    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        container_name: str,
        key: str,
    ) -> None:
        super().__init__(coordinator, device, key)
        self._container_name = container_name

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return super().available and data is not None and self._container_name in data.containers


class ContainerStateSensor(_ContainerEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CONTAINER_STATES
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, container_name: str
    ) -> None:
        super().__init__(coordinator, device, container_name, "state")

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data
        if data is None or self._container_name not in data.containers:
            return None
        state = data.containers[self._container_name].state
        return state if state in CONTAINER_STATES else "unknown"

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        if data is None or self._container_name not in data.containers:
            return None
        return {"health": data.containers[self._container_name].health}


class ContainerStatsSensor(_ContainerEntity):
    _attr_entity_registry_enabled_default = False
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        container_name: str,
        key: str,
    ) -> None:
        super().__init__(coordinator, device, container_name, key)
        self._key = key
        self._release_stats: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        first = not self.coordinator.stats_wanted
        self._release_stats = self.coordinator.add_stats_consumer()
        if first:
            # The last refresh ran without stats; fetch them now.
            await self.coordinator.async_request_refresh()

    async def async_will_remove_from_hass(self) -> None:
        if self._release_stats is not None:
            self._release_stats()
            self._release_stats = None
        await super().async_will_remove_from_hass()

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data
        if data is None:
            return None
        stats = data.stats.get(self._container_name)
        if stats is None:
            return None
        return stats.cpu_percent if self._key == "cpu" else stats.mem_percent


class ContainerHealthSensor(_ContainerEntity):
    """The container's health check result, read from the live container list."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = HEALTH_STATES

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, container_name: str
    ) -> None:
        super().__init__(coordinator, device, container_name, "health")

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data
        if data is None or self._container_name not in data.containers:
            return None
        return data.containers[self._container_name].health or "none"


class _HealthCoordinatorEntity(_ContainerEntity):
    """A container sensor that also reads a feature coordinator beside the live list."""

    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        container_name: str,
        key: str,
        feature: HealthCoordinator | BackupsCoordinator,
    ) -> None:
        super().__init__(coordinator, device, container_name, key)
        self._feature = feature

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Listening also keeps the feature coordinator polling.
        self.async_on_remove(self._feature.async_add_listener(self.async_write_ha_state))

    def _container(self) -> Container | None:
        data = self.coordinator.data
        return None if data is None else data.containers.get(self._container_name)

    @property
    def available(self) -> bool:
        return (
            super().available
            and not self._feature.stopped
            and self._feature.data is not None
            and self._feature.last_update_success
        )


class ContainerUptimeSensor(_HealthCoordinatorEntity):
    """Uptime over the last 7 days in percent, as McHarbor reports it."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        container_name: str,
        health: HealthCoordinator,
    ) -> None:
        super().__init__(coordinator, device, container_name, "uptime", health)
        self._health = health

    def _record(self) -> HealthRecord | None:
        container = self._container()
        if container is None or self._health.data is None:
            return None
        return self._health.data.get(container.id)

    @property
    def available(self) -> bool:
        record = self._record()
        return super().available and record is not None and record.uptime_percent is not None

    @property
    def native_value(self) -> float | None:
        record = self._record()
        return None if record is None else record.uptime_percent

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        record = self._record()
        if record is None:
            return None
        return {
            "outages": record.outages,
            "downtime_minutes": record.downtime_minutes,
            "last_failure_at": (
                record.last_failure_at.isoformat() if record.last_failure_at else None
            ),
            "observed_days": record.observed_days,
        }


class LastBackupSensor(_HealthCoordinatorEntity):
    """When the container was last backed up successfully."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        container_name: str,
        backups: BackupsCoordinator,
    ) -> None:
        super().__init__(coordinator, device, container_name, "last_backup", backups)
        self._backups = backups

    def _runs(self) -> list[BackupRun]:
        container = self._container()
        if container is None or self._backups.data is None:
            return []
        return runs_of(self._backups.data, container)

    def _last(self) -> tuple[datetime, bool] | None:
        """(time, estimated) of the newest successful backup.

        The time is the run's completion time. A run McHarbor sends without one falls back
        to its start time, which is an estimate and is flagged as such.
        """
        done = [
            (run.completed_at or run.started_at, run.completed_at is None)
            for run in self._runs()
            if run.operation == OPERATION_BACKUP and run.status == STATUS_SUCCESS
        ]
        known = [(t, estimated) for t, estimated in done if t is not None]
        return max(known, key=lambda item: item[0], default=None)

    @property
    def native_value(self) -> datetime | None:
        last = self._last()
        return None if last is None else last[0]

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        runs = self._runs()
        if not runs:
            return None
        latest = max(runs, key=lambda r: r.started_at or _EPOCH)
        last = self._last()
        return {
            "status": latest.status,
            "plan": latest.plan_name,
            "size": latest.archive_size,
            "error": latest.error,
            # True when the time is a start time because McHarbor sent no completion time.
            "estimated": last is not None and last[1],
        }
