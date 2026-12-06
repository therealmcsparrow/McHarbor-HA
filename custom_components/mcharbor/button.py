"""Buttons: restart stacks and containers."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry
from .actions import PERM_CONTAINERS, PERM_STACKS, ContainerControl, StackControl
from .coordinator import EnvironmentCoordinator
from .entity import track_new_objects

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    for env_id, coordinator in data.environments.items():
        can_stacks = data.permissions.has(PERM_STACKS, env_id)
        can_containers = data.permissions.has(PERM_CONTAINERS, env_id)
        if not (can_stacks or can_containers):
            continue

        def stack_entities(device, stack, coordinator=coordinator, allowed=can_stacks):
            if not allowed:
                return []
            # None: look again later, the stack may stop being protected.
            return (
                None if stack.protected else [StackRestartButton(coordinator, device, stack.name)]
            )

        def container_entities(device, container, coordinator=coordinator, allowed=can_containers):
            if not allowed:
                return []
            return (
                None
                if container.protected
                else [ContainerRestartButton(coordinator, device, container.name)]
            )

        entry.async_on_unload(
            track_new_objects(
                hass,
                entry,
                data,
                env_id,
                coordinator,
                async_add_entities,
                stack_entities=stack_entities,
                container_entities=container_entities,
            )
        )


class StackRestartButton(StackControl, ButtonEntity):
    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, stack_name: str
    ) -> None:
        super().__init__(coordinator, device, stack_name, "restart")

    async def async_press(self) -> None:
        await self._run("restart", "Restart")


class ContainerRestartButton(ContainerControl, ButtonEntity):
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, container_name: str
    ) -> None:
        super().__init__(coordinator, device, container_name, "restart")

    async def async_press(self) -> None:
        await self._run("restart", "Restart")
