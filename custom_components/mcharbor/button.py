"""Buttons: restart stacks and containers; start, stop or restart all of an environment."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry
from .actions import (
    PERM_CONTAINERS,
    ContainerControl,
    StackControl,
    action_failed,
    run_action,
)
from .api.models import Container
from .const import DOMAIN
from .coordinator import EnvironmentCoordinator
from .entity import McHarborEntity, environment_device, track_new_objects
from .features import entity_features, scoped_permissions

PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)

type BulkAction = Literal["start", "stop", "restart"]

# The containers each bulk action applies to, by state.
_BULK_FROM: dict[str, frozenset[str]] = {
    "start": frozenset({"created", "exited"}),
    "stop": frozenset({"running", "paused", "restarting"}),
    "restart": frozenset({"running"}),
}
_BULK_VERB = {"start": "Start", "stop": "Stop", "restart": "Restart"}
# Containers acted on at the same time by one press.
_BULK_CONCURRENCY = 4
_MAX_LISTED = 10
_HA_IMAGE_NAMES = frozenset({"home-assistant", "homeassistant"})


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
        if can_containers:
            device = environment_device(data, data.environment_info[env_id])
            async_add_entities(
                EnvironmentContainersButton(coordinator, device, action)
                for action in ("start", "stop", "restart")
            )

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


def is_home_assistant(container: Container) -> bool:
    """True for a container that runs Home Assistant (by its image name)."""
    repo = container.image.split("@", 1)[0]
    name = repo.rsplit("/", 1)[-1].split(":", 1)[0]
    return name.lower() in _HA_IMAGE_NAMES


class EnvironmentContainersButton(McHarborEntity, ButtonEntity):
    """Start, stop or restart every container of an environment that it applies to.

    Protected containers are skipped, and so is Home Assistant's own container when
    stopping or restarting: Home Assistant would cut off the press it is running.
    """

    _attr_entity_registry_enabled_default = False
    _assist_control = True

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, action: BulkAction
    ) -> None:
        super().__init__(coordinator, device, f"{action}_all_containers")
        self._action: BulkAction = action

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None

    def _targets(self) -> list[Container]:
        data = self.coordinator.data
        if data is None:
            return []
        wanted = _BULK_FROM[self._action]
        return [
            c
            for c in data.containers.values()
            if c.state in wanted
            and not c.protected
            and not (self._action != "start" and is_home_assistant(c))
        ]

    async def async_press(self) -> None:
        if self.coordinator.data is None:
            raise action_failed()
        targets = self._targets()
        if not targets:
            return
        data = self.coordinator.config_entry.runtime_data
        env_id = self.coordinator.env_id
        action = self._action
        verb = _BULK_VERB[action]
        limit = asyncio.Semaphore(_BULK_CONCURRENCY)

        async def one(container: Container) -> None:
            async with limit:
                await run_action(
                    self.hass,
                    data,
                    self.coordinator,
                    label=f"{verb} container {container.name}",
                    entity_id=self.entity_id,
                    call=lambda: data.client.container_action(env_id, container.id, action),
                    permission=PERM_CONTAINERS,
                    refresh_stacks=container.stack_name is not None,
                )

        results = await asyncio.gather(*(one(c) for c in targets), return_exceptions=True)
        failed: list[str] = []
        for container, outcome in zip(targets, results, strict=True):
            if isinstance(outcome, HomeAssistantError):
                if outcome.translation_key == "permission_denied":
                    raise outcome  # every other container fails the same way
                failed.append(container.name)
            elif isinstance(outcome, BaseException):
                raise outcome
        if failed:
            _LOGGER.warning("%s all containers: %d of %d failed", verb, len(failed), len(targets))
            listed = ", ".join(sorted(failed)[:_MAX_LISTED])
            if len(failed) > _MAX_LISTED:
                listed += ", …"
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="bulk_action_failed",
                translation_placeholders={
                    "failed": str(len(failed)),
                    "total": str(len(targets)),
                    "containers": listed,
                },
            )
