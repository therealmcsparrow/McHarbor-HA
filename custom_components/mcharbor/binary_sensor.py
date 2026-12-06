"""Binary sensors: environment connectivity."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry
from .coordinator import EnvironmentCoordinator
from .entity import McHarborEntity, environment_device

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
