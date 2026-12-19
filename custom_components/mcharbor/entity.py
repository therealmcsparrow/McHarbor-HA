"""Base entity and device helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.models import Container, Environment, Stack
from .const import ASSIST_FOLLOW, ASSIST_HIDE_ALL, ASSIST_HIDE_CONTROLS, CONF_ASSIST, DOMAIN
from .coordinator import EnvironmentCoordinator
from .filters import Selection, follows_container, follows_stack

if TYPE_CHECKING:
    from . import McHarborConfigEntry, McHarborData

MANUFACTURER = "McHarbor"


def instance_device(data: McHarborData) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, data.instance_id)},
        name="McHarbor",
        manufacturer=MANUFACTURER,
        model="Instance",
        sw_version=data.version,
    )


def _parent_id(data: McHarborData, env_id: str, *identifiers: str) -> str | None:
    """Registry id of the first parent device that exists, or None."""
    coordinator = data.environments[env_id]
    registry = dr.async_get(coordinator.hass)
    entry_id = coordinator.config_entry.entry_id
    for identifier in identifiers:
        if device := registry.async_get_device_by_identifier((DOMAIN, identifier), entry_id):
            return device.id
    return None


def _with_parent(info: DeviceInfo, parent_id: str | None) -> DeviceInfo:
    if parent_id is not None:
        info["via_device_id"] = parent_id
    return info


def environment_device(data: McHarborData, env: Environment) -> DeviceInfo:
    return _with_parent(
        DeviceInfo(
            identifiers={(DOMAIN, f"{data.instance_id}_{env.id}")},
            name=env.name or env.id,
            manufacturer=MANUFACTURER,
            model="Environment",
        ),
        _parent_id(data, env.id, data.instance_id),
    )


def stack_device(data: McHarborData, env_id: str, stack: Stack) -> DeviceInfo:
    # Stack names are unique per instance, so the identifier carries no environment.
    return _with_parent(
        DeviceInfo(
            identifiers={(DOMAIN, f"{data.instance_id}_stack_{stack.name}")},
            name=stack.name,
            manufacturer=MANUFACTURER,
            model="Stack",
        ),
        _parent_id(data, env_id, f"{data.instance_id}_{env_id}"),
    )


def _kept_stack(data: McHarborData, env_id: str, own_identifier: str) -> str | None:
    """Stack a container already hangs under, if that stack still exists.

    McHarbor drops a hand-made stack link when it recreates a container, so the
    API stops naming the stack. The device then stays where it is.
    """
    coordinator = data.environments[env_id]
    snapshot = coordinator.data
    if snapshot is None:
        return None
    registry = dr.async_get(coordinator.hass)
    entry_id = coordinator.config_entry.entry_id
    own = registry.async_get_device_by_identifier((DOMAIN, own_identifier), entry_id)
    parent = registry.async_get(own.via_device_id) if own and own.via_device_id else None
    if parent is None:
        return None
    for name in snapshot.stacks:
        if (DOMAIN, f"{data.instance_id}_stack_{name}") in parent.identifiers:
            return name
    return None


def container_device(data: McHarborData, env_id: str, container: Container) -> DeviceInfo:
    own_identifier = f"{data.instance_id}_{env_id}_container_{container.name}"
    parents = [f"{data.instance_id}_{env_id}"]
    stack_name = container.stack_name or _kept_stack(data, env_id, own_identifier)
    if stack_name:
        # Falls back to the environment if the stack device is not registered.
        parents.insert(0, f"{data.instance_id}_stack_{stack_name}")
    return _with_parent(
        DeviceInfo(
            identifiers={(DOMAIN, own_identifier)},
            name=container.name,
            manufacturer=MANUFACTURER,
            model="Container",
        ),
        _parent_id(data, env_id, *parents),
    )


def track_new_objects(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    data: McHarborData,
    env_id: str,
    coordinator: EnvironmentCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    *,
    stack_entities: Callable[[DeviceInfo, Stack], list[McHarborEntity] | None],
    container_entities: Callable[[DeviceInfo, Container], list[McHarborEntity] | None],
) -> Callable[[], None]:
    """Add entities for stacks and containers not seen yet; returns the unsubscribe.

    The factories return the entities for one object, or None to skip it for now
    (it is looked at again on the next update). Containers seen before their stack
    are moved under the stack device once it exists. Stacks and containers the include
    filters do not follow get no device and no entities; environment entities are not
    created here and are never filtered.
    """
    selection = Selection.from_options(entry.options)
    seen: set[str] = set()
    under_stack: set[str] = set()  # containers already confirmed under their stack
    devices = dr.async_get(hass)

    def _reparent(container: Container, name: str) -> None:
        """Move a container seen before its stack from the environment to the stack."""
        stack_dev = devices.async_get_device_by_identifier(
            (DOMAIN, f"{data.instance_id}_stack_{container.stack_name}"), entry.entry_id
        )
        if stack_dev is None:
            return
        own = devices.async_get_device_by_identifier(
            (DOMAIN, f"{data.instance_id}_{env_id}_container_{name}"), entry.entry_id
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
        containers = list(snapshot.containers.values())
        for name, stack in snapshot.stacks.items():
            if not follows_stack(selection, name, containers):
                continue
            if (key := f"stack:{name}") not in seen:
                device = stack_device(data, env_id, stack)
                # Register now so containers of this stack resolve their parent below.
                devices.async_get_or_create(config_entry_id=entry.entry_id, **device)
                if (created := stack_entities(device, stack)) is not None:
                    seen.add(key)
                    new.extend(created)
        for name, container in snapshot.containers.items():
            if not follows_container(selection, container):
                continue
            if (key := f"container:{name}") not in seen:
                device = container_device(data, env_id, container)
                if (created := container_entities(device, container)) is not None:
                    seen.add(key)
                    new.extend(created)
            elif container.stack_name and name not in under_stack:
                _reparent(container, name)
        if new:
            async_add_entities(new)

    _add_new()
    return coordinator.async_add_listener(_add_new)


def apply_assist(entity: Entity, options: Mapping[str, Any], *, control: bool = False) -> None:
    """Give a new entity the hidden-by-integration default when the Assist option asks.

    Home Assistant exposes an entity to voice only if it is not hidden when it first
    decides, so this keeps it out of Assist. It acts at registration only: an entity
    that is already registered keeps what the registry recorded. `follow` (and an
    absent option) changes nothing, so Home Assistant's own defaults apply.
    """
    mode = options.get(CONF_ASSIST, ASSIST_FOLLOW)
    if mode == ASSIST_HIDE_ALL or (mode == ASSIST_HIDE_CONTROLS and control):
        entity._attr_entity_registry_visible_default = False


class McHarborEntity(CoordinatorEntity[EnvironmentCoordinator]):
    """Entity attached to one device; the unique id is `<device identifier>_<key>`."""

    _attr_has_entity_name = True
    # True for switches, buttons and updates: what "Hide controls" hides.
    _assist_control = False

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, key: str
    ) -> None:
        super().__init__(coordinator)
        apply_assist(self, coordinator.config_entry.options, control=self._assist_control)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_{key}"
        self._attr_translation_key = key

    def with_pending_approval(self, attrs: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """`attrs` plus `pending_approval` (the approval id) while an action is held."""
        data: McHarborData = self.coordinator.config_entry.runtime_data
        pending = data.approvals.pending_for(self.entity_id)
        if pending is None:
            return attrs
        return {**(attrs or {}), "pending_approval": pending}

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return self.with_pending_approval()
