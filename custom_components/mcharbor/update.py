"""Update entities: image update checks for stacks and containers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry
from .actions import PERM_CONTAINERS, PERM_STACKS, ContainerControl, StackControl, action_failed
from .api.models import UpdateInfo
from .coordinator import EnvironmentCoordinator, UpdateCoordinator
from .entity import track_new_objects

PARALLEL_UPDATES = 0

MANAGED_STACK = "managed"
_MAX_ERROR_LEN = 200
_DIGEST_LEN = 12
# Stacks have no digests; these fixed values only tell "current" from "update available".
_STACK_CURRENT = "current"
_STACK_AVAILABLE = "update available"


def _short_digest(value: str | None) -> str | None:
    """First 12 hex characters of a digest, without the `sha256:` prefix."""
    if not value:
        return None
    return value.removeprefix("sha256:")[:_DIGEST_LEN]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    for env_id, coordinator in data.environments.items():
        updates = data.updates[env_id]
        can_stacks = data.permissions.has(PERM_STACKS, env_id)
        can_containers = data.permissions.has(PERM_CONTAINERS, env_id)

        def stack_entities(
            device, stack, coordinator=coordinator, updates=updates, install=can_stacks
        ):
            if stack.type != MANAGED_STACK:
                return []  # discovered stacks cannot be updated through McHarbor
            if stack.protected:
                return None  # look again later, it may stop being protected
            return [StackUpdate(coordinator, device, stack.name, updates, install)]

        def container_entities(
            device, container, coordinator=coordinator, updates=updates, install=can_containers
        ):
            if container.protected:
                return None
            return [ContainerUpdate(coordinator, device, container.name, updates, install)]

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


class _CheckedUpdate:
    """Shared behaviour: check results come from the UpdateCoordinator.

    The entity's own coordinator stays the environment coordinator (it provides the
    object and the call-time guards); this mixin adds the update coordinator on top.
    """

    _updates: UpdateCoordinator
    _attr_supported_features = UpdateEntityFeature(0)

    def _setup_updates(self, updates: UpdateCoordinator, can_install: bool) -> None:
        self._updates = updates
        if can_install:
            self._attr_supported_features = UpdateEntityFeature.INSTALL

    # hooks ------------------------------------------------------------------

    def _info(self) -> UpdateInfo | None:
        raise NotImplementedError

    def _register(self) -> None:
        raise NotImplementedError

    def _unregister(self) -> None:
        raise NotImplementedError

    def _versions(self, info: UpdateInfo) -> tuple[str | None, str | None]:
        raise NotImplementedError

    # entity -----------------------------------------------------------------

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()  # type: ignore[misc]
        self.async_on_remove(  # type: ignore[attr-defined]
            self._updates.async_add_listener(self.async_write_ha_state)  # type: ignore[attr-defined]
        )
        self._register()
        self.async_on_remove(self._unregister)  # type: ignore[attr-defined]

    @property
    def available(self) -> bool:
        return super().available and self._updates.last_update_success  # type: ignore[misc]

    def _checked(self) -> tuple[str | None, str | None]:
        """(installed, latest); both None while unknown (no result, or a failed check)."""
        info = self._info()
        if info is None or info.error:
            return None, None
        return self._versions(info)

    @property
    def installed_version(self) -> str | None:
        return self._checked()[0]

    @property
    def latest_version(self) -> str | None:
        return self._checked()[1]

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        info = self._info()
        if info is not None and info.error:
            # The server's text only, capped; never the key.
            return self.with_pending_approval({"check_error": info.error[:_MAX_ERROR_LEN]})
        return self.with_pending_approval()


class StackUpdate(_CheckedUpdate, StackControl, UpdateEntity):
    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        stack_name: str,
        updates: UpdateCoordinator,
        can_install: bool,
    ) -> None:
        super().__init__(coordinator, device, stack_name, "update")
        self._setup_updates(updates, can_install)

    def _info(self) -> UpdateInfo | None:
        data = self._updates.data
        return data.stacks.get(self._stack_name) if data is not None else None

    def _register(self) -> None:
        self._updates.register_stack(self._stack_name)

    def _unregister(self) -> None:
        self._updates.unregister_stack(self._stack_name)

    def _versions(self, info: UpdateInfo) -> tuple[str | None, str | None]:
        return _STACK_CURRENT, _STACK_AVAILABLE if info.update_available else _STACK_CURRENT

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        stack = self._stack
        if stack is None or stack.protected or stack.type != MANAGED_STACK:
            raise action_failed()
        if await self._run("update", "Update"):
            # Checked now, so the entity shows the result as soon as the install ends.
            await self._updates.async_refresh()


class ContainerUpdate(_CheckedUpdate, ContainerControl, UpdateEntity):
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: EnvironmentCoordinator,
        device: DeviceInfo,
        container_name: str,
        updates: UpdateCoordinator,
        can_install: bool,
    ) -> None:
        super().__init__(coordinator, device, container_name, "update")
        self._setup_updates(updates, can_install)

    def _info(self) -> UpdateInfo | None:
        data = self._updates.data
        return data.containers.get(self._container_name) if data is not None else None

    def _register(self) -> None:
        self._updates.register_container(self._container_name)

    def _unregister(self) -> None:
        self._updates.unregister_container(self._container_name)

    def _versions(self, info: UpdateInfo) -> tuple[str | None, str | None]:
        installed = _short_digest(info.current)
        if not info.update_available:
            return installed, installed
        remote = _short_digest(info.remote)
        return installed, remote if remote is not None else installed

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        # The container Id changes on recreate, so _run reads the current one.
        if await self._run("recreate", "Update"):
            # Checked now, so the entity shows the result as soon as the install ends.
            await self._updates.async_refresh()
