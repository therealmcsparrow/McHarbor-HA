"""Binary sensors: environment connectivity."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import McHarborConfigEntry
from .coordinator import EnvironmentCoordinator
from .entity import McHarborEntity, apply_assist, environment_device
from .features import entity_features, scoped_permissions
from .maintenance import MaintenanceCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    async_add_entities(
        EnvironmentConnectedSensor(
            coordinator, environment_device(data, data.environment_info[env_id])
        )
        for env_id, coordinator in data.environments.items()
    )
    maintenance = data.maintenance
    if maintenance is None:
        return
    for env_id in data.environments:
        enabled = entity_features(scoped_permissions(data.permissions, env_id), entry.options)
        if "maintenance" in enabled and env_id in maintenance.env_ids:
            device = environment_device(data, data.environment_info[env_id])
            async_add_entities([MaintenanceSensor(maintenance, device, env_id)])


class MaintenanceSensor(CoordinatorEntity[MaintenanceCoordinator], BinarySensorEntity):
    """On while the environment is in maintenance."""

    _attr_has_entity_name = True
    _attr_translation_key = "maintenance"

    def __init__(
        self, coordinator: MaintenanceCoordinator, device: DeviceInfo, env_id: str
    ) -> None:
        super().__init__(coordinator)
        apply_assist(self, coordinator.config_entry.options)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_maintenance"
        self._env_id = env_id

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.data is not None
            and not self.coordinator.stopped_for(self._env_id)
        )

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data
        return data is not None and self._env_id in data.states

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        state = None if data is None else data.states.get(self._env_id)
        if state is None:
            return None
        return {
            "reason": state.reason,
            "until": state.until.isoformat() if state.until else None,
            "source": state.source,
        }


class EnvironmentConnectedSensor(McHarborEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: EnvironmentCoordinator, device) -> None:
        super().__init__(coordinator, device, "connected")

    @property
    def available(self) -> bool:
        # An offline environment is a valid state (off), not an unavailable one.
        return True

    @property
    def is_on(self) -> bool:
        data = self.coordinator.data
        return bool(
            self.coordinator.last_update_success and data is not None and data.environment.connected
        )
