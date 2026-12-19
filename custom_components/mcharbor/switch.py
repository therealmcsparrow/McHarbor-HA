"""Switches: start and stop stacks and containers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry
from .actions import ContainerControl, StackControl
from .coordinator import EnvironmentCoordinator
from .entity import track_new_objects
from .features import entity_features, scoped_permissions

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    for env_id, coordinator in data.environments.items():
        enabled = entity_features(scoped_permissions(data.permissions, env_id), entry.options)
        can_stacks = "stack_control" in enabled
        can_containers = "container_control" in enabled
        if not (can_stacks or can_containers):
            continue

        def stack_entities(device, stack, coordinator=coordinator, allowed=can_stacks):
            if not allowed:
                return []
            # None: look again later, the stack may stop being protected.
            return (
                None if stack.protected else [StackRunningSwitch(coordinator, device, stack.name)]
            )

        def container_entities(device, container, coordinator=coordinator, allowed=can_containers):
            if not allowed:
                return []
            return (
                None
                if container.protected
                else [ContainerRunningSwitch(coordinator, device, container.name)]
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


class StackRunningSwitch(StackControl, SwitchEntity):
    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, stack_name: str
    ) -> None:
        super().__init__(coordinator, device, stack_name, "running")

    @property
    def is_on(self) -> bool | None:
        stack = self._stack
        return None if stack is None else stack.status in ("running", "partial")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._run("up", "Start")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._run("stop", "Stop")


class ContainerRunningSwitch(ContainerControl, SwitchEntity):
    _attr_entity_registry_enabled_default = False

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, container_name: str
    ) -> None:
        super().__init__(coordinator, device, container_name, "running")

    @property
    def is_on(self) -> bool | None:
        container = self._container
        return None if container is None else container.state == "running"

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._run("start", "Start")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._run("stop", "Stop")
