"""Sensors: environment, stack and container state."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import McHarborConfigEntry
from .alerts import AlertsCoordinator
from .api.models import AlertEvent, Container, Stack
from .coordinator import EnvironmentCoordinator
from .entity import McHarborEntity, environment_device, track_new_objects

PARALLEL_UPDATES = 0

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
        async_add_entities(
            [
                ContainersRunningSensor(
                    coordinator, environment_device(data, data.environment_info[env_id])
                )
            ]
        )
        if data.alerts is not None:
            async_add_entities(
                [
                    FiringAlertsSensor(
                        data.alerts,
                        environment_device(data, data.environment_info[env_id]),
                        env_id,
                    )
                ]
            )
        entry.async_on_unload(
            _track_environment(hass, entry, env_id, coordinator, async_add_entities)
        )


def _track_environment(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    env_id: str,
    coordinator: EnvironmentCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> Callable[[], None]:
    # A function of its own so the factories bind this environment's coordinator.
    def stack_entities(device: DeviceInfo, stack: Stack) -> list[McHarborEntity]:
        return [StackStatusSensor(coordinator, device, stack.name)]

    def container_entities(device: DeviceInfo, container: Container) -> list[McHarborEntity]:
        return [
            ContainerStateSensor(coordinator, device, container.name),
            ContainerStatsSensor(coordinator, device, container.name, "cpu"),
            ContainerStatsSensor(coordinator, device, container.name, "memory"),
        ]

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


class ContainersRunningSensor(McHarborEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: EnvironmentCoordinator, device: DeviceInfo) -> None:
        super().__init__(coordinator, device, "containers_running")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None

    @property
    def native_value(self) -> int | None:
        data = self.coordinator.data
        if data is None:
            return None
        return sum(1 for c in data.containers.values() if c.state == "running")


class FiringAlertsSensor(CoordinatorEntity[AlertsCoordinator], SensorEntity):
    """Number of firing alerts of one environment (instance-level alerts count nowhere)."""

    _attr_has_entity_name = True
    _attr_translation_key = "firing_alerts"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: AlertsCoordinator, device: DeviceInfo, env_id: str) -> None:
        super().__init__(coordinator)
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
