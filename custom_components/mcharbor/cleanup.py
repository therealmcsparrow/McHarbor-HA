"""Devices of containers and stacks that are gone from McHarbor."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api.models import is_transient_name
from .const import DOMAIN
from .features import entity_features, scoped_permissions
from .filters import (
    DEVICE_CONTAINER,
    DEVICE_ENVIRONMENT,
    DEVICE_INSTANCE,
    DEVICE_STACK,
    Selection,
    follows_container,
    follows_stack,
    gated_feature,
)

if TYPE_CHECKING:
    from . import McHarborConfigEntry, McHarborData

_LOGGER = logging.getLogger(__name__)

_STORE_VERSION = 1

# Features whose entities need the alerts coordinator.
_ALERT_FEATURES = frozenset({"alerts", "alert_ack"})


def container_name(data: McHarborData, device: dr.DeviceEntry) -> tuple[str, str] | None:
    """(environment id, container name) of a container device of this entry, else None."""
    for domain, identifier in device.identifiers:
        if domain != DOMAIN:
            continue
        for env_id in data.environments:
            prefix = f"{data.instance_id}_{env_id}_container_"
            if identifier.startswith(prefix):
                return env_id, identifier.removeprefix(prefix)
    return None


def stack_name(data: McHarborData, device: dr.DeviceEntry) -> str | None:
    """Stack name of a stack device of this entry, else None."""
    prefix = f"{data.instance_id}_stack_"
    for domain, identifier in device.identifiers:
        if domain == DOMAIN and identifier.startswith(prefix):
            return identifier.removeprefix(prefix)
    return None


def gone(data: McHarborData, device: dr.DeviceEntry) -> bool | None:
    """Whether McHarbor no longer has a container or stack device's object.

    True when gone, False when it is there, and None when that cannot be told: an
    environment that was not read successfully, or not a container or stack device.
    """
    if (found := container_name(data, device)) is not None:
        env_id, name = found
        coordinator = data.environments[env_id]
        if not coordinator.last_update_success or coordinator.data is None:
            return None
        return name not in coordinator.data.containers
    if (stack := stack_name(data, device)) is not None:
        # Stack names are unique per instance, so the device names no environment:
        # it is there if any environment has it, and gone only if every one was read.
        unread = False
        for coordinator in data.environments.values():
            if not coordinator.last_update_success or coordinator.data is None:
                unread = True
            elif stack in coordinator.data.stacks:
                return False
        return None if unread else True
    return None


def remove_transient_devices(
    registry: dr.DeviceRegistry, entry: McHarborConfigEntry, data: McHarborData
) -> None:
    """Drop devices registered for a name a container only had during a recreate.

    Earlier versions added those as containers of their own; they never come back.
    """
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        found = container_name(data, device)
        if found is not None and is_transient_name(found[1]):
            registry.async_remove_device(device.id)


def remove_unfollowed_devices(
    registry: dr.DeviceRegistry, entry: McHarborConfigEntry, data: McHarborData
) -> None:
    """Drop container and stack devices the include filters no longer follow.

    Runs at setup, so a changed selection takes effect on reload. A device is judged only
    when McHarbor still has its object and the environment was read: one that is gone is
    left to `GoneDeviceRemover`, and an unreadable environment is never judged. A stack
    device is dropped only when no environment follows it.
    """
    selection = Selection.from_options(entry.options)
    if selection.is_empty:
        return
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if (found := container_name(data, device)) is not None:
            env_id, name = found
            snapshot = data.environments[env_id].data
            container = snapshot.containers.get(name) if snapshot is not None else None
            if container is not None and not follows_container(selection, container):
                registry.async_remove_device(device.id)
        elif (stack := stack_name(data, device)) is not None:
            if _stack_unfollowed(data, selection, stack):
                registry.async_remove_device(device.id)


def _device_kind(data: McHarborData, device: dr.DeviceEntry) -> tuple[str, str, str | None] | None:
    """(kind, device identifier, environment id or None) of a device of this entry."""
    if (found := container_name(data, device)) is not None:
        env_id, name = found
        return DEVICE_CONTAINER, f"{data.instance_id}_{env_id}_container_{name}", env_id
    if (stack := stack_name(data, device)) is not None:
        return DEVICE_STACK, f"{data.instance_id}_stack_{stack}", None
    for domain, identifier in device.identifiers:
        if domain != DOMAIN:
            continue
        if identifier == data.instance_id:
            return DEVICE_INSTANCE, identifier, None
        for env_id in data.environments:
            if identifier == f"{data.instance_id}_{env_id}":
                return DEVICE_ENVIRONMENT, identifier, env_id
    return None


def remove_disabled_feature_entities(
    entities: er.EntityRegistry,
    devices: dr.DeviceRegistry,
    entry: McHarborConfigEntry,
    data: McHarborData,
) -> None:
    """Drop entities of features that are not on, so they do not linger as unavailable.

    Runs at setup, so switching a feature off (or losing the permission behind it) takes
    effect on reload. The rule is `entity_features`, the one the platforms create entities
    by; which feature an entity belongs to comes from the table in `filters`. An entity is
    judged by the permissions of its environment; stack entities carry no environment, so
    they stay while any environment still has the feature. Entities of an environment this
    entry does not follow, and entities the table does not know, are left alone.
    """
    enabled = {
        env_id: entity_features(scoped_permissions(data.permissions, env_id), entry.options)
        for env_id in data.environments
    }
    # The alert entities hang off the one alerts coordinator, which exists only when the key
    # holds `alerts.view` globally. With the permission scoped to environments it is None,
    # and the entities of an earlier setup would only sit there unavailable.
    if data.alerts is None:
        enabled = {env_id: features - _ALERT_FEATURES for env_id, features in enabled.items()}
    anywhere = frozenset().union(*enabled.values())
    # The instance device's entities (approvals) are judged by the key as a whole.
    instance = entity_features(data.permissions, entry.options)
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        device = devices.async_get(entity.device_id) if entity.device_id else None
        kind = _device_kind(data, device) if device is not None else None
        if kind is None:
            continue
        device_kind, identifier, env_id = kind
        prefix = f"{identifier}_"
        if not entity.unique_id.startswith(prefix):
            continue
        feature = gated_feature(device_kind, entity.unique_id.removeprefix(prefix))
        if feature is None:
            continue
        if device_kind == DEVICE_INSTANCE:
            allowed = instance
        elif not enabled:
            continue  # no environment was set up: nothing to judge the others by
        else:
            allowed = anywhere if env_id is None else enabled[env_id]
        if feature not in allowed:
            entities.async_remove(entity.entity_id)


def _stack_unfollowed(data: McHarborData, selection: Selection, stack: str) -> bool:
    """True if every environment was read, one has the stack, and none follows it."""
    present = False
    for coordinator in data.environments.values():
        snapshot = coordinator.data
        if snapshot is None:
            return False
        if stack in snapshot.stacks:
            present = True
            if follows_stack(selection, stack, snapshot.containers.values()):
                return False
    return present


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, _STORE_VERSION, f"{DOMAIN}_gone_{entry_id}")


async def async_remove_gone_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the stored "gone since" times of an entry."""
    await _store(hass, entry_id).async_remove()


class GoneDeviceRemover:
    """Removes a container or stack device once its object is gone for `after`.

    When each device was first seen gone is stored, so a restart of Home Assistant
    does not restart the wait. Seen again before the time is up clears it.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: McHarborConfigEntry,
        data: McHarborData,
        after: timedelta,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._data = data
        self._after = after
        self._store = _store(hass, entry.entry_id)
        self._since: dict[str, datetime] = {}  # device identifier -> first seen gone

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        since = stored.get("since")
        for identifier, value in (since if isinstance(since, dict) else {}).items():
            if isinstance(identifier, str) and isinstance(value, str):
                if (parsed := dt_util.parse_datetime(value)) is not None:
                    self._since[identifier] = parsed

    def start(self) -> None:
        """Check on every environment update (and once now); stops on unload."""
        for coordinator in self._data.environments.values():
            self._entry.async_on_unload(coordinator.async_add_listener(self.check))
        self.check()

    @callback
    def check(self) -> None:
        registry = dr.async_get(self._hass)
        now = dt_util.utcnow()
        changed = False
        keep: set[str] = set()  # gone, or not known; their time stays
        for device in dr.async_entries_for_config_entry(registry, self._entry.entry_id):
            identifier = next((i for d, i in device.identifiers if d == DOMAIN), None)
            if identifier is None:
                continue
            state = gone(self._data, device)
            if state is not True:
                if state is None:
                    keep.add(identifier)  # an unreadable environment never restarts the wait
                continue
            keep.add(identifier)
            since = self._since.get(identifier)
            if since is None:
                self._since[identifier] = now
                changed = True
            elif now - since >= self._after:
                _LOGGER.info("Removing device %s: gone from McHarbor since %s", device.name, since)
                registry.async_remove_device(device.id)
                del self._since[identifier]
                changed = True
        # Back again, or the device was deleted: forget the time.
        for identifier in set(self._since) - keep:
            del self._since[identifier]
            changed = True
        if changed:
            # Written now, not delayed: changes are rare, and a reload right after
            # must read them back.
            self._hass.async_create_task(
                self._store.async_save(
                    {"since": {i: t.isoformat() for i, t in self._since.items()}}
                ),
                f"{DOMAIN}_save_gone_devices",
            )
