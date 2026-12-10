"""Per-environment data coordinator."""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api.client import McHarborClient
from .api.errors import (
    McHarborApiError,
    McHarborAuthError,
    McHarborConnectionError,
    McHarborError,
    McHarborPermissionError,
)
from .api.models import (
    Container,
    ContainerStats,
    Environment,
    HostDisk,
    HostInfo,
    Stack,
    UpdateInfo,
    recreated_name,
)
from .api.sse import SseEvent
from .api.status import COMPOSE_PROJECT_LABEL, derive_stack_status
from .const import (
    DOMAIN,
    FALLBACK_POLL_INTERVAL,
    HOST_POLL_INTERVAL,
    RESYNC_INTERVAL,
    STACKS_REFETCH_DEBOUNCE,
    UPDATE_CHECK_DEBOUNCE,
    UPDATE_RETRY_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

_HEALTH_PAREN_RE = re.compile(r"\s*\((?:health:\s*)?(?:healthy|unhealthy|starting)\)")

_STACKS_TOLERATED = (McHarborConnectionError, McHarborApiError, McHarborPermissionError)

_RUNNING_ACTIONS = frozenset({"start", "unpause", "restart"})
_EXITED_ACTIONS = frozenset({"die", "stop", "kill"})
_REFRESH_ACTIONS = frozenset({"create", "destroy", "rename"})


@dataclass
class EnvironmentData:
    """Snapshot of one environment. Containers, stacks and stats are keyed by name."""

    environment: Environment
    containers: dict[str, Container]
    stacks: dict[str, Stack]
    stats: dict[str, ContainerStats]


class EnvironmentCoordinator(DataUpdateCoordinator[EnvironmentData]):
    """Holds containers, stacks and stats for a single McHarbor environment."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: McHarborClient,
        environment: Environment,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{environment.id}",
            update_interval=FALLBACK_POLL_INTERVAL,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=STACKS_REFETCH_DEBOUNCE, immediate=False
            ),
        )
        self.client = client
        self.env_id = environment.id
        self.stream_connected = False
        self._stats_consumers = 0
        self._stacks_failing = False
        self._event_count = 0
        self._stacks_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=STACKS_REFETCH_DEBOUNCE,
            immediate=False,
            function=self._async_refetch_stacks,
        )

    # ---- stats consumers ------------------------------------------------

    @property
    def stats_wanted(self) -> bool:
        return self._stats_consumers > 0

    def add_stats_consumer(self) -> Callable[[], None]:
        """Register a stats entity; call the returned function to unregister (once)."""
        self._stats_consumers += 1
        released = False

        def _release() -> None:
            nonlocal released
            if not released:
                released = True
                self._stats_consumers -= 1

        return _release

    # ---- stream state ---------------------------------------------------

    def set_stream_connected(self, connected: bool) -> None:
        changed = connected != self.stream_connected
        self.stream_connected = connected
        self.update_interval = RESYNC_INTERVAL if connected else FALLBACK_POLL_INTERVAL
        if changed and not connected:
            # The pending timer still runs on the old interval; a refresh re-arms it.
            self._track_refresh()

    # ---- polling --------------------------------------------------------

    async def _async_update_data(self) -> EnvironmentData:
        events_before = self._event_count
        try:
            environments = await self.client.get_environments()
            environment = next((e for e in environments if e.id == self.env_id), None)
            if environment is None:
                raise UpdateFailed(f"environment {self.env_id} not found") from None
            if not environment.connected:
                raise UpdateFailed(f"environment {self.env_id} is not connected") from None
            by_name = self._by_name(await self.client.get_containers(self.env_id))
            try:
                stacks = await self.client.get_stacks(self.env_id)
            except _STACKS_TOLERATED as err:
                self._log_stacks_failure("fetch", err)
                stacks = list(self.data.stacks.values()) if self.data else []
            else:
                self._stacks_failing = False
            stats: dict[str, ContainerStats] = {}
            if self.stats_wanted:
                by_id = await self.client.get_container_stats(self.env_id)
                id_to_name = {c.id: c.name for c in by_name.values()}
                stats = {id_to_name[cid]: s for cid, s in by_id.items() if cid in id_to_name}
        except McHarborAuthError as err:
            raise ConfigEntryAuthFailed("API key rejected") from err
        except (McHarborConnectionError, McHarborApiError, McHarborPermissionError) as err:
            raise UpdateFailed(f"update failed: {type(err).__name__}") from None
        if self._event_count != events_before:
            # A container event was patched into the data this refresh is about to
            # replace; one debounced follow-up refresh (never a loop) restores it.
            self._track_refresh()
        return EnvironmentData(
            environment=environment,
            containers=by_name,
            stacks={s.name: s for s in stacks},
            stats=stats,
        )

    def _by_name(self, listed: list[Container]) -> dict[str, Container]:
        """The listed containers by name, without the temporary ones of an update.

        Those would become devices of their own that outlive the update. But while a
        known container is recreated (an image pull can take minutes) only one with a
        temporary name is left of it; that one stands in, so its entities stay available.
        """
        by_name = {c.name: c for c in listed if not c.transient}
        known = self.data.containers if self.data else {}
        for container in listed:
            if not container.transient or container.helper:
                continue
            name = recreated_name(container.name)
            if name is not None and name in known and name not in by_name:
                by_name[name] = replace(container, name=name)
        return by_name

    # ---- live events ----------------------------------------------------

    def apply_container_event(self, event: SseEvent) -> None:
        """Patch one container from a Docker event and recompute its stack status."""
        data = self.data
        payload = event.data
        action = payload.get("action")
        if data is None or not isinstance(action, str):
            return
        if action in _REFRESH_ACTIONS:
            self._track_refresh()
            return

        actor = payload.get("actor")
        actor = actor if isinstance(actor, dict) else {}
        attrs = actor.get("attributes")
        attrs = attrs if isinstance(attrs, dict) else {}

        container = self._match_container(data, attrs.get("name"), actor.get("id"))
        if container is None:
            return

        if action in _RUNNING_ACTIONS:
            patched = replace(container, state="running")
        elif action in _EXITED_ACTIONS:
            patched = replace(container, state="exited")
        elif action == "pause":
            patched = replace(container, state="paused")
        elif action.startswith("health_status"):
            health = action.partition(":")[2].strip()
            if health not in ("healthy", "unhealthy", "starting"):
                return
            base = _HEALTH_PAREN_RE.sub("", container.status)
            patched = replace(container, status=f"{base} ({health})")
        else:
            return

        containers = {**data.containers, container.name: patched}
        stacks = data.stacks
        project = attrs.get(COMPOSE_PROJECT_LABEL) or container.labels.get(COMPOSE_PROJECT_LABEL)
        if project is None:
            project = container.stack_name
        stack = stacks.get(project) if isinstance(project, str) else None
        if stack is not None:
            status = derive_stack_status(
                c.state
                for c in containers.values()
                if (c.labels.get(COMPOSE_PROJECT_LABEL) or c.stack_name) == project
            )
            if status != stack.status:
                stacks = {**stacks, stack.name: replace(stack, status=status)}

        # Not async_set_updated_data: that re-arms the refresh timer, so a busy
        # event stream would starve the periodic resync and stats refresh.
        self._event_count += 1
        self.data = replace(data, containers=containers, stacks=stacks)
        self.async_update_listeners()

    def _track_refresh(self) -> None:
        """Request a (debounced) refresh as a task HA tracks and cancels on unload."""
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{DOMAIN}_{self.env_id}_refresh"
        )

    @staticmethod
    def _match_container(data: EnvironmentData, name: object, cid: object) -> Container | None:
        if isinstance(name, str) and name in data.containers:
            return data.containers[name]
        if isinstance(cid, str):
            return next((c for c in data.containers.values() if c.id == cid), None)
        return None

    # ---- debounced stacks refetch ---------------------------------------

    async def async_request_stacks_refresh(self) -> None:
        await self._stacks_debouncer.async_call()

    async def _async_refetch_stacks(self) -> None:
        if self.data is None or not self.last_update_success:
            return  # a failed environment stays failed until a full refresh succeeds
        try:
            stacks = await self.client.get_stacks(self.env_id)
        except McHarborAuthError:
            _LOGGER.warning("Stacks refetch for environment %s rejected the API key", self.env_id)
            return
        except _STACKS_TOLERATED as err:
            self._log_stacks_failure("refetch", err)
            return
        self._stacks_failing = False
        if self.data is None or not self.last_update_success:
            return
        # Not async_set_updated_data: it re-arms the refresh timer and would mark a
        # failed environment as available again.
        self.data = replace(self.data, stacks={s.name: s for s in stacks})
        self.async_update_listeners()

    def _log_stacks_failure(self, what: str, err: Exception) -> None:
        """Warn when stacks start failing, debug while they keep failing."""
        level = logging.DEBUG if self._stacks_failing else logging.WARNING
        self._stacks_failing = True
        _LOGGER.log(
            level,
            "Stacks %s for environment %s failed, keeping previous: %s",
            what,
            self.env_id,
            type(err).__name__,
        )

    async def async_shutdown(self) -> None:
        self._stacks_debouncer.async_shutdown()
        await super().async_shutdown()


@dataclass
class UpdateData:
    """Update-check results; stacks and containers are both keyed by name."""

    stacks: dict[str, UpdateInfo]
    containers: dict[str, UpdateInfo]


class UpdateCoordinator(DataUpdateCoordinator[UpdateData]):
    """Registry update checks for the objects whose update entity is enabled.

    Checks are slow and may hit registry rate limits, so only registered objects
    are checked, and never faster than the configured interval (plus one debounced
    check when a new entity registers).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: McHarborClient,
        env: EnvironmentCoordinator,
        interval_hours: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{env.env_id}_updates",
            update_interval=timedelta(hours=interval_hours),
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=UPDATE_CHECK_DEBOUNCE, immediate=False
            ),
        )
        self.client = client
        self.env = env
        self.env_id = env.env_id
        self._stacks: set[str] = set()
        self._containers: set[str] = set()
        self._configured_interval = timedelta(hours=interval_hours)
        self._env_ok = env.last_update_success
        self._unsub_env = env.async_add_listener(self._on_env_update)

    def _on_env_update(self) -> None:
        """When the environment goes from failed to OK, retry a failed check now."""
        ok = self.env.last_update_success
        recovered = ok and not self._env_ok
        self._env_ok = ok
        if recovered and not self.last_update_success:
            self.config_entry.async_create_background_task(
                self.hass, self.async_request_refresh(), f"{DOMAIN}_{self.env_id}_update_retry"
            )

    async def async_shutdown(self) -> None:
        # The environment coordinator may already be shut down, which drops its listeners.
        with contextlib.suppress(KeyError):
            self._unsub_env()
        await super().async_shutdown()

    # ---- registration (called by the enabled update entities) -------------

    def register_stack(self, name: str) -> None:
        self._register(self._stacks, name)

    def unregister_stack(self, name: str) -> None:
        self._stacks.discard(name)

    def register_container(self, name: str) -> None:
        self._register(self._containers, name)

    def unregister_container(self, name: str) -> None:
        self._containers.discard(name)

    def _register(self, registered: set[str], name: str) -> None:
        if name in registered:
            return
        registered.add(name)
        # A new entity gets a value soon; setup and entity adding never wait on it.
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{DOMAIN}_{self.env_id}_update_check"
        )

    # ---- polling ----------------------------------------------------------

    async def _async_update_data(self) -> UpdateData:
        stack_names = sorted(self._stacks)
        ids: dict[str, str] = {}  # current container id -> name (ids change on recreate)
        try:
            if self._containers:
                # Listed fresh, not taken from the environment snapshot: right after a
                # recreate the snapshot can still hold the old, removed id, which the
                # server would skip, leaving the entity unknown instead of up to date.
                current = {
                    c.name: c
                    for c in await self.client.get_containers(self.env_id)
                    if not c.transient
                }
                for name in sorted(self._containers):
                    if (container := current.get(name)) is not None:
                        ids[container.id] = name
            stacks = (
                await self.client.check_stack_updates(self.env_id, stack_names)
                if stack_names
                else {}
            )
            by_id = (
                await self.client.check_container_updates(self.env_id, list(ids))
                if ids
                else {}
            )
        except McHarborAuthError as err:
            raise ConfigEntryAuthFailed("API key rejected") from err
        except McHarborError as err:
            # Retry soon instead of waiting out a long configured interval.
            self.update_interval = UPDATE_RETRY_INTERVAL
            raise UpdateFailed(f"update check failed: {type(err).__name__}") from None
        self.update_interval = self._configured_interval
        return UpdateData(
            stacks={n: i for n, i in stacks.items() if n in self._stacks},
            containers={ids[cid]: info for cid, info in by_id.items() if cid in ids},
        )


@dataclass
class HostData:
    """The Docker host of one environment; `disk` is None when it cannot be read."""

    info: HostInfo
    disk: HostDisk | None


class HostCoordinator(DataUpdateCoordinator[HostData]):
    """Host CPU, memory, load, disk and system facts of one environment.

    Polled only while one of its sensors is enabled. The disk reading is optional:
    servers that do not offer it, or cannot read the host filesystem, leave it None.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: McHarborClient, env_id: str
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{env_id}_host",
            update_interval=HOST_POLL_INTERVAL,
        )
        self.client = client
        self.env_id = env_id

    async def _async_update_data(self) -> HostData:
        try:
            info = await self.client.get_host_info(self.env_id)
        except McHarborAuthError as err:
            raise ConfigEntryAuthFailed("API key rejected") from err
        except McHarborError as err:
            raise UpdateFailed(f"host info failed: {type(err).__name__}") from None
        try:
            disk: HostDisk | None = await self.client.get_host_disk(self.env_id)
        except McHarborAuthError as err:
            raise ConfigEntryAuthFailed("API key rejected") from err
        except McHarborError as err:
            _LOGGER.debug(
                "Host disk of environment %s unavailable: %s", self.env_id, type(err).__name__
            )
            disk = None
        return HostData(info=info, disk=disk)
