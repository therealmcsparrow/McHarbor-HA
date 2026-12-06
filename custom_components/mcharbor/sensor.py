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
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry, McHarborData
from .api.models import Container
from .const import DOMAIN
from .coordinator import EnvironmentCoordinator
from .entity import McHarborEntity, container_device, environment_device, stack_device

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
        entry.async_on_unload(
            _track_new_objects(hass, entry, data, env_id, coordinator, async_add_entities)
        )


def _track_new_objects(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    data: McHarborData,
    env_id: str,
    coordinator: EnvironmentCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> Callable[[], None]:
    """Add entities for stacks and containers not seen yet; returns the unsubscribe."""
    seen: set[str] = set()
    under_stack: set[str] = set()  # containers already confirmed under their stack
    devices = dr.async_get(hass)

    def _reparent(container: Container, name: str) -> None:
        """Move a container seen before its stack from the environment to the stack."""
        entry_id = entry.entry_id
        stack_dev = devices.async_get_device_by_identifier(
            (DOMAIN, f"{data.instance_id}_stack_{container.stack_name}"), entry_id
        )
        if stack_dev is None:
            return
        own = devices.async_get_device_by_identifier(
            (DOMAIN, f"{data.instance_id}_{env_id}_container_{name}"), entry_id
        )
        if own is None:
            return  # entities not added yet; try again on the next update
        if own.via_device_id != stack_dev.id:
            devices.async_update_device(own.id, via_device_id=stack_dev.id)
        under_stack.add(name)

    @callback
    def _add_new() -> None:
        snapshot = coordinator.data
        if snapshot is None:
            return
        new: list[McHarborEntity] = []
        # Stacks first so a container's parent device exists when it is registered.
        for name, stack in snapshot.stacks.items():
            if (key := f"stack:{name}") not in seen:
                seen.add(key)
                device = stack_device(data, env_id, stack)
                # Register now so containers of this stack resolve their parent below.
                devices.async_get_or_create(config_entry_id=entry.entry_id, **device)
                new.append(StackStatusSensor(coordinator, device, name))
        for name, container in snapshot.containers.items():
            if (key := f"container:{name}") not in seen:
                seen.add(key)
                device = container_device(data, env_id, container)
                new.extend(
                    [
                        ContainerStateSensor(coordinator, device, name),
                        ContainerStatsSensor(coordinator, device, name, "cpu"),
                        ContainerStatsSensor(coordinator, device, name, "memory"),
                    ]
                )
            elif container.stack_name and name not in under_stack:
                _reparent(container, name)
        if new:
            async_add_entities(new)

    _add_new()
    return coordinator.async_add_listener(_add_new)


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
