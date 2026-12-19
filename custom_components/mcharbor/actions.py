"""Shared runner for stack and container actions (one call per press, never retried)."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from .api.errors import McHarborApprovalRequired, McHarborError, McHarborPermissionError
from .api.models import Container, Stack
from .const import DOMAIN
from .coordinator import EnvironmentCoordinator, UpdateCoordinator
from .entity import McHarborEntity

if TYPE_CHECKING:
    from . import McHarborData

_LOGGER = logging.getLogger(__name__)

PERM_STACKS = "stacks.manage"
PERM_CONTAINERS = "containers.manage"
MANAGED_STACK = "managed"  # the only stacks McHarbor can update

# A permission name such as "stacks.manage"; anything else is not shown.
_PERMISSION_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_MAX_PERMISSION_LEN = 64


def named_permission(err: McHarborPermissionError) -> str | None:
    """The permission McHarbor says is missing, if it is a plain permission name."""
    name = err.permission
    if isinstance(name, str) and len(name) <= _MAX_PERMISSION_LEN and _PERMISSION_RE.match(name):
        return name
    return None


def _permission_name(err: McHarborPermissionError, fallback: str | None) -> str:
    """The missing permission's name only; never the raw exception text."""
    return named_permission(err) or fallback or "unknown"


def action_failed() -> HomeAssistantError:
    return HomeAssistantError(translation_domain=DOMAIN, translation_key="action_failed")


async def run_action(
    hass: HomeAssistant,
    data: McHarborData,
    coordinator: EnvironmentCoordinator,
    *,
    label: str,
    entity_id: str,
    call: Callable[[], Awaitable[None]],
    permission: str | None = None,
    refresh_stacks: bool = False,
) -> bool:
    """Run one API call; True when it completed, False when it was held for approval.

    `permission` names the permission the action needs; it is shown when the server
    does not say which one is missing. `refresh_stacks` also refetches the stacks
    (container actions change their stack's status).
    """
    try:
        await call()
    except McHarborApprovalRequired as err:
        data.approvals.track(err.hold, label=label, entity_id=entity_id, coordinator=coordinator)
        return False
    except McHarborPermissionError as err:
        _LOGGER.warning("%s was denied (%s)", label, type(err).__name__)
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="permission_denied",
            translation_placeholders={"permission": _permission_name(err, permission)},
        ) from None
    except McHarborError as err:
        _LOGGER.warning("%s failed (%s)", label, type(err).__name__)
        raise action_failed() from None
    await coordinator.async_request_refresh()
    if refresh_stacks:
        await coordinator.async_request_stacks_refresh()
    return True


async def install_update(
    data: McHarborData,
    coordinator: EnvironmentCoordinator,
    updates: UpdateCoordinator | None,
    *,
    kind: Literal["container", "stack"],
    name: str,
    entity_id: str,
    verb: str = "update",
) -> bool:
    """Install the update of one container (recreate it) or managed stack (update it).

    The one install path of the update entity and of the Install button. True when it
    completed (the update check is then repeated, so the entity shows the result as soon as
    the install ends); False when it was held for approval.
    """
    snapshot = coordinator.data
    client = data.client
    env_id = coordinator.env_id
    if kind == "container":
        container = snapshot.containers.get(name) if snapshot is not None else None
        if container is None or container.protected:
            raise action_failed()
        container_id = container.id  # read now: a recreated container has a new id
        done = await run_action(
            coordinator.hass,
            data,
            coordinator,
            label=f"{verb} container {name}",
            entity_id=entity_id,
            call=lambda: client.recreate_container(env_id, container_id),
            permission=PERM_CONTAINERS,
            refresh_stacks=container.stack_name is not None,
        )
    else:
        stack = snapshot.stacks.get(name) if snapshot is not None else None
        if stack is None or stack.protected or stack.type != MANAGED_STACK:
            raise action_failed()
        done = await run_action(
            coordinator.hass,
            data,
            coordinator,
            label=f"{verb} stack {name}",
            entity_id=entity_id,
            call=lambda: client.stack_action(env_id, name, "update"),
            permission=PERM_STACKS,
        )
    if done and updates is not None:
        await updates.async_refresh()
    return done


class StackControl(McHarborEntity):
    """Base of the stack switch, button and update: one stack, API calls by stack name."""

    _assist_control = True

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, stack_name: str, key: str
    ) -> None:
        super().__init__(coordinator, device, key)
        self._stack_name = stack_name

    @property
    def _stack(self) -> Stack | None:
        data = self.coordinator.data
        return data.stacks.get(self._stack_name) if data is not None else None

    @property
    def available(self) -> bool:
        stack = self._stack
        return super().available and stack is not None and not stack.protected

    async def _run(self, action: Literal["up", "stop", "restart"], verb: str) -> bool:
        """Run a stack action; False when it was held for approval."""
        stack = self._stack
        if stack is None or stack.protected:
            raise action_failed()
        data: McHarborData = self.coordinator.config_entry.runtime_data
        env_id = self.coordinator.env_id
        name = self._stack_name
        return await run_action(
            self.hass,
            data,
            self.coordinator,
            label=f"{verb} stack {name}",
            entity_id=self.entity_id,
            call=lambda: data.client.stack_action(env_id, name, action),
            permission=PERM_STACKS,
        )


class ContainerControl(McHarborEntity):
    """Base of the container switch and button.

    The container Id changes when a container is recreated, so it is read from the
    coordinator at call time and never cached.
    """

    _assist_control = True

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
    def _container(self) -> Container | None:
        data = self.coordinator.data
        return data.containers.get(self._container_name) if data is not None else None

    @property
    def available(self) -> bool:
        container = self._container
        return super().available and container is not None and not container.protected

    async def _run(self, action: Literal["start", "stop", "restart"], verb: str) -> bool:
        """Run a container action on its current id; False when held for approval."""
        container = self._container
        if container is None or container.protected:
            raise action_failed()
        data: McHarborData = self.coordinator.config_entry.runtime_data
        env_id = self.coordinator.env_id
        container_id = container.id
        return await run_action(
            self.hass,
            data,
            self.coordinator,
            label=f"{verb} container {self._container_name}",
            entity_id=self.entity_id,
            call=lambda: data.client.container_action(env_id, container_id, action),
            permission=PERM_CONTAINERS,
            refresh_stacks=container.stack_name is not None,
        )
