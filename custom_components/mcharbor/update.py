"""Update entities: image update checks for stacks and containers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry
from .actions import MANAGED_STACK, ContainerControl, StackControl, install_update
from .api.models import Container, ServiceUpdate, UpdateInfo
from .coordinator import EnvironmentCoordinator, UpdateCoordinator
from .entity import track_new_objects
from .features import entity_features, scoped_permissions

PARALLEL_UPDATES = 0

_MAX_ERROR_LEN = 200
_DIGEST_LEN = 12
# Stacks have no digests; these fixed values only tell "current" from "update available".
_STACK_CURRENT = "current"
_STACK_AVAILABLE = "update available"


_MAX_SUMMARY_LEN = 255
# Set by most images (OCI annotation); Docker copies image labels onto the container.
VERSION_LABEL = "org.opencontainers.image.version"
_COMPOSE_PROJECT = "com.docker.compose.project"
_COMPOSE_SERVICE = "com.docker.compose.service"


def _short_digest(value: str | None) -> str | None:
    """First 12 hex characters of a digest, without the `sha256:` prefix."""
    if not value:
        return None
    return value.removeprefix("sha256:")[:_DIGEST_LEN]


def image_tag(image: str | None) -> str | None:
    """The tag of an image reference: `latest` when it names none, None for a bare id."""
    if not image or image.startswith("sha256:"):
        return None
    ref, _, digest = image.partition("@")
    last = ref.rsplit("/", 1)[-1]  # a registry port is not a tag
    if ":" in last:
        return last.rsplit(":", 1)[1] or None
    return None if digest else "latest"


def _with_digest(text: str | None, digest: str | None) -> str | None:
    short = _short_digest(digest)
    if text and short:
        return f"{text} ({short})"
    return text or short


def image_versions(
    container: Container | None,
    image: str | None,
    current: str | None,
    remote: str | None,
    update_available: bool,
) -> tuple[str | None, str | None]:
    """(installed, latest) for one image.

    Installed is the image's version label when it has one, else its tag and digest.
    McHarbor compares digests only, so the new image's version number is unknown:
    latest names the tag and the new digest.
    """
    if container is not None:
        image = container.image or image
        label = (container.labels.get(VERSION_LABEL) or "").strip() or None
    else:
        label = None
    tag = image_tag(image)
    installed = label or _with_digest(tag, current)
    if not update_available or not remote:
        return installed, installed
    latest = _with_digest(tag, remote)
    return installed, latest if latest is not None else installed


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    for env_id, coordinator in data.environments.items():
        enabled = entity_features(scoped_permissions(data.permissions, env_id), entry.options)
        if "updates" not in enabled:
            continue
        updates = data.updates[env_id]
        can_stacks = "stack_control" in enabled
        can_containers = "container_control" in enabled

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

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        # The check decides whether an update exists; these strings only describe it.
        return latest_version != installed_version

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

    def _service_container(self, svc: ServiceUpdate) -> Container | None:
        data = self.coordinator.data
        if data is None:
            return None
        cid = svc.container_id
        if cid:
            for container in data.containers.values():
                if container.id and (container.id.startswith(cid) or cid.startswith(container.id)):
                    return container
        for container in data.containers.values():
            labels = container.labels
            if (
                labels.get(_COMPOSE_PROJECT) == self._stack_name
                and labels.get(_COMPOSE_SERVICE) == svc.name
            ):
                return container
        return None

    def _service_versions(self, info: UpdateInfo) -> list[tuple[str, str | None, str | None]]:
        """(service, installed, latest) per service."""
        return [
            (
                svc.name,
                *image_versions(
                    self._service_container(svc),
                    svc.image,
                    svc.current,
                    svc.remote,
                    svc.update_available,
                ),
            )
            for svc in info.services
        ]

    def _versions(self, info: UpdateInfo) -> tuple[str | None, str | None]:
        rows = self._service_versions(info)
        updated = [row for row in rows if row[1] != row[2]]
        lead = updated[0] if updated else (rows[0] if rows else None)
        if lead is None or lead[1] is None:
            # Nothing to name (no service results): say only whether there is an update.
            return _STACK_CURRENT, _STACK_AVAILABLE if info.update_available else _STACK_CURRENT
        name, installed, latest = lead
        if len(rows) > 1:
            installed = f"{name}: {installed}"
            latest = f"{name}: {latest}"
            if len(updated) > 1:
                latest += f" (+{len(updated) - 1} more)"
        if info.update_available and not updated:
            latest = _STACK_AVAILABLE
        return installed, latest

    @property
    def release_summary(self) -> str | None:
        info = self._info()
        if info is None or info.error or not info.update_available:
            return None
        lines = [
            f"{name}: {installed} → {latest}"
            for name, installed, latest in self._service_versions(info)
            if installed != latest
        ]
        if not lines:
            return None
        summary = "\n".join(lines)
        if len(summary) > _MAX_SUMMARY_LEN:
            summary = summary[: _MAX_SUMMARY_LEN - 1] + "…"
        return summary

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        await install_update(
            self.coordinator.config_entry.runtime_data,
            self.coordinator,
            self._updates,
            kind="stack",
            name=self._stack_name,
            entity_id=self.entity_id,
            verb="Update",
        )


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
        return image_versions(
            self._container, info.image, info.current, info.remote, info.update_available
        )

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        # The container Id changes on recreate, so the helper reads the current one.
        await install_update(
            self.coordinator.config_entry.runtime_data,
            self.coordinator,
            self._updates,
            kind="container",
            name=self._container_name,
            entity_id=self.entity_id,
            verb="Update",
        )
