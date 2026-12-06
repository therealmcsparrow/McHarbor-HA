"""Base entity and device helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.models import Container, Environment, Stack
from .const import DOMAIN
from .coordinator import EnvironmentCoordinator

if TYPE_CHECKING:
    from . import McHarborData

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


def container_device(data: McHarborData, env_id: str, container: Container) -> DeviceInfo:
    parents = [f"{data.instance_id}_{env_id}"]
    if container.stack_name:
        # Falls back to the environment if the stack device is not registered.
        parents.insert(0, f"{data.instance_id}_stack_{container.stack_name}")
    return _with_parent(
        DeviceInfo(
            identifiers={(DOMAIN, f"{data.instance_id}_{env_id}_container_{container.name}")},
            name=container.name,
            manufacturer=MANUFACTURER,
            model="Container",
        ),
        _parent_id(data, env_id, *parents),
    )


class McHarborEntity(CoordinatorEntity[EnvironmentCoordinator]):
    """Entity attached to one device; the unique id is `<device identifier>_<key>`."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: EnvironmentCoordinator, device: DeviceInfo, key: str
    ) -> None:
        super().__init__(coordinator)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_{key}"
        self._attr_translation_key = key
