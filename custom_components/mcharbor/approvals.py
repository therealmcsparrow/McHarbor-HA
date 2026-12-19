"""Follows actions that McHarbor holds for approval.

One poll task per approval. The tracker never re-sends the held action; the only
write it ever makes is the single `execute` call for an approved request, and that
is never retried.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import unquote

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api.client import McHarborClient, normalize_url
from .api.models import Approval, ApprovalHold
from .const import APPROVAL_POLL_INTERVAL, CONF_URL, DOMAIN, EVENT_APPROVAL
from .features import holds_follow_through

if TYPE_CHECKING:
    from asyncio import Task

    from . import McHarborConfigEntry, McHarborData
    from .coordinator import EnvironmentCoordinator

_LOGGER = logging.getLogger(__name__)

APPROVALS_ROUTE = "/oncall/approvals"
NOTIFICATION_TITLE = "McHarbor approval"
MAX_TEXT = 100

# Notification texts. Persistent notifications are not translated by HA.
MSG_WAITING = "{label} is waiting for approval in McHarbor"
MSG_APPROVED_MANUAL = "Approved: run it in McHarbor"
MSG_LOST = "Tracking of {label} stopped unexpectedly. Check McHarbor"
MSG_EXECUTING = "{label} is approved and is being run"
MSG_FAILED = "{label} was approved, but running it failed. Check McHarbor"
MSG_ENDED = {
    "denied": "{label} was denied in McHarbor",
    "expired": "{label} expired before it was approved",
    "cancelled": "{label} was cancelled in McHarbor",
}
LINK_TEXT = "Open approvals in McHarbor"

STATE_PENDING = "pending"
STATE_EXECUTED = "executed"
STATE_FAILED = "failed"

_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~&])")
_WHITESPACE = re.compile(r"\s+")

STORAGE_VERSION = 1


def _approval_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, list[str]]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}_approvals_{entry_id}")


async def async_remove_approval_store(hass: HomeAssistant, entry: McHarborConfigEntry) -> None:
    """Delete the stored approval ids of a removed entry."""
    await _approval_store(hass, entry.entry_id).async_remove()

# The only routes the integration itself calls (see api/client.py). A held request is
# replayed with `execute` only when it is exactly one of these; anything else
# (down, prune, exec, file writes, ...) is left for the user to run in McHarbor.
EXECUTABLE_ROUTES: dict[str, frozenset[str]] = {
    "containers": frozenset({"start", "stop", "restart", "recreate"}),
    "stacks": frozenset({"up", "stop", "restart", "update"}),
}


def is_executable_route(method: str, path: str) -> bool:
    """True if a held request is one of the integration's own action routes."""
    if method.upper() != "POST":
        return False
    parts = path.split("?", 1)[0].split("/")
    # ["", "api", kind, ref, action]
    if len(parts) != 5 or parts[0] != "" or parts[1] != "api":
        return False
    _, _, kind, ref, action = parts
    return bool(ref) and action in EXECUTABLE_ROUTES.get(kind, frozenset())


def _clean(text: str) -> str:
    """Single line, capped; server text is never trusted."""
    return _WHITESPACE.sub(" ", text).strip()[:MAX_TEXT]


def _escape(text: str) -> str:
    return _MARKDOWN_SPECIAL.sub(r"\\\1", text)


@dataclass
class _Tracked:
    hold: ApprovalHold
    label: str
    entity_id: str | None
    coordinator: EnvironmentCoordinator | None
    task: Task[None] | None = None
    execute_started: bool = False
    error_logged: bool = False
    ended: bool = field(default=False)


class ApprovalTracker:
    """Notification, event and entity attribute for each approval held by McHarbor."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: McHarborConfigEntry,
        client: McHarborClient,
        data: McHarborData,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._data = data
        self._tracked: dict[str, _Tracked] = {}
        self._finished: set[str] = set()
        self._stopped = False
        # Ids of approvals Home Assistant itself requested. Only these are ever resumed.
        self._store = _approval_store(hass, entry.entry_id)
        self._owned: set[str] = set()
        self._removed: set[str] = set()
        self._loaded = False
        self._load_lock = asyncio.Lock()

    # ---- public ---------------------------------------------------------

    @property
    def tracked_count(self) -> int:
        return len(self._tracked)

    def pending_for(self, entity_id: str | None) -> str | None:
        if entity_id is None:
            return None
        for approval_id, item in self._tracked.items():
            if item.entity_id == entity_id:
                return approval_id
        return None

    def track(
        self,
        hold: ApprovalHold,
        *,
        label: str,
        entity_id: str | None,
        coordinator: EnvironmentCoordinator | None,
    ) -> None:
        """Follow an approval Home Assistant just requested, and remember its id."""
        approval_id = hold.approval_id
        if self._stopped or not approval_id or approval_id in self._finished:
            return
        if approval_id not in self._tracked:
            self._owned.add(approval_id)
            self._removed.discard(approval_id)
            self._persist()
        self._start(hold, label=label, entity_id=entity_id, coordinator=coordinator)

    def _start(
        self,
        hold: ApprovalHold,
        *,
        label: str,
        entity_id: str | None,
        coordinator: EnvironmentCoordinator | None,
    ) -> None:
        approval_id = hold.approval_id
        if (
            self._stopped
            or not approval_id
            or approval_id in self._tracked
            or approval_id in self._finished
        ):
            return
        label = _clean(label)
        item = _Tracked(hold, label, entity_id, coordinator)
        self._tracked[hold.approval_id] = item
        self._notify(item, MSG_WAITING.format(label=_escape(label)))
        self._fire(item, STATE_PENDING)
        self._entities_changed(item)
        item.task = self._entry.async_create_background_task(
            self._hass, self._poll(item), f"mcharbor_approval_{hold.approval_id}"
        )

    async def resume(self) -> None:
        """Pick up approvals Home Assistant itself requested before a restart.

        The server lists every pending approval of the key's user, including ones
        requested elsewhere. Those are ignored: only ids stored by `track` count.
        """
        try:
            await self._load()
        except Exception as err:  # noqa: BLE001 - never block start-up
            _LOGGER.warning("Reading stored approvals failed (%s)", type(err).__name__)
            return
        if not self._owned:
            return
        seen: set[str] = set()
        complete = True
        for status in ("pending", "approved"):
            try:
                rows = await self._client.get_my_approvals(status)
            except Exception as err:  # noqa: BLE001 - never block start-up
                _LOGGER.warning("Resuming %s approvals failed (%s)", status, type(err).__name__)
                complete = False
                continue
            for row in rows:
                if not row.id or row.id not in self._owned:
                    continue
                seen.add(row.id)
                if self._stopped or row.id in self._finished or row.id in self._tracked:
                    continue
                entity_id, coordinator = self._locate(row)
                label = _clean(f"{row.method} {row.resource_name}")
                if status == "approved":
                    # An execute may already have been tried before the restart, so
                    # a resumed approved row is never executed here; the user does it.
                    self._finished.add(row.id)
                    self._forget(row.id)
                    item = _Tracked(ApprovalHold(row.id, row.category, 0, row.expires_at),
                                    label, entity_id, coordinator)
                    self._notify(item, f"{_escape(label)}\n\n{MSG_APPROVED_MANUAL}")
                    continue
                hold = ApprovalHold(row.id, row.category, 0, row.expires_at)
                self._start(hold, label=label, entity_id=entity_id, coordinator=coordinator)
        if complete and not self._stopped:
            # Stored ids the server no longer lists as pending or approved are terminal.
            for approval_id in self._owned - seen - set(self._tracked) - self._finished:
                self._forget(approval_id)

    async def _load(self) -> None:
        async with self._load_lock:
            if self._loaded:
                return
            stored = await self._store.async_load()
            ids = stored.get("ids") if isinstance(stored, dict) else None
            if isinstance(ids, list):
                self._owned |= {i for i in ids if isinstance(i, str) and i} - self._removed
            self._loaded = True

    def _persist(self) -> None:
        if self._stopped:
            return
        self._entry.async_create_background_task(
            self._hass, self._save(), f"{DOMAIN}_approvals_save"
        )

    async def _save(self) -> None:
        try:
            await self._load()
            await self._store.async_save({"ids": sorted(self._owned)})
        except Exception as err:  # noqa: BLE001 - storage trouble must not break tracking
            _LOGGER.warning("Saving approval ids failed (%s)", type(err).__name__)

    def _forget(self, approval_id: str) -> None:
        """Drop an id that reached a terminal state."""
        self._owned.discard(approval_id)
        self._removed.add(approval_id)
        self._persist()

    async def stop(self) -> None:
        self._stopped = True
        tasks = [i.task for i in self._tracked.values() if i.task is not None]
        self._tracked.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ---- polling --------------------------------------------------------

    async def _poll(self, item: _Tracked) -> None:
        approval_id = item.hold.approval_id
        interval = APPROVAL_POLL_INTERVAL.total_seconds()
        last_status = STATE_PENDING  # last status the server really reported
        try:
            while not item.ended and not self._stopped:
                await asyncio.sleep(interval)
                try:
                    approval: Approval | None = await self._client.get_approval(approval_id)
                except Exception as err:  # noqa: BLE001 - keep polling
                    approval = None
                    if not item.error_logged:
                        item.error_logged = True
                        _LOGGER.warning("Polling approval failed (%s)", type(err).__name__)
                if approval is not None:
                    last_status = approval.status
                status = last_status
                expires = (approval.expires_at if approval else None) or item.hold.expires_at

                if approval is None:
                    continue  # nothing new; expiry is judged only on a fresh answer
                if status == STATE_EXECUTED:
                    await self._finish(item, STATE_EXECUTED, dismiss=True, refresh=True)
                elif status in MSG_ENDED:
                    await self._finish(item, status, message=MSG_ENDED[status])
                elif (
                    status == STATE_PENDING
                    and expires is not None
                    and expires <= dt_util.utcnow()
                ):
                    await self._finish(item, "expired", message=MSG_ENDED["expired"])
                elif status == "approved" and not item.execute_started:
                    await self._on_approved(item, approval)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Following an approval failed (%s)", type(err).__name__)
        finally:
            if not item.ended and not self._stopped:
                await self._finish(item, STATE_FAILED, message=MSG_LOST)

    async def _on_approved(self, item: _Tracked, approval: Approval) -> None:
        if not holds_follow_through(self._data.permissions) or not is_executable_route(
            approval.method, approval.path
        ):
            await self._finish(item, "approved", message=MSG_APPROVED_MANUAL, fire=False)
            return
        item.execute_started = True  # exactly one attempt, never retried
        self._notify(item, MSG_EXECUTING.format(label=_escape(_clean(item.label))))
        try:
            await self._client.execute_approval(item.hold.approval_id)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Running an approved action failed (%s)", type(err).__name__)
            await self._finish(item, STATE_FAILED, message=MSG_FAILED, refresh=True)

    async def _finish(
        self,
        item: _Tracked,
        state: str,
        *,
        message: str | None = None,
        dismiss: bool = False,
        fire: bool = True,
        refresh: bool = False,
    ) -> None:
        item.ended = True
        approval_id = item.hold.approval_id
        self._finished.add(approval_id)
        self._forget(approval_id)
        if self._tracked.get(approval_id) is item:
            del self._tracked[approval_id]
        if dismiss:
            persistent_notification.async_dismiss(self._hass, self._notification_id(approval_id))
        elif message is not None:
            text = message.format(label=_escape(_clean(item.label))) if "{label}" in message else (
                f"{_escape(_clean(item.label))}\n\n{message}"
            )
            self._notify(item, text)
        if fire:
            self._fire(item, state)
        self._entities_changed(item)
        if refresh and item.coordinator is not None:
            await item.coordinator.async_request_refresh()
            await item.coordinator.async_request_stacks_refresh()
            # An approved update changes what the update entity should show; without
            # a check it would say "update available" until the next interval.
            updates = self._data.updates.get(item.coordinator.env_id)
            if updates is not None and (item.entity_id or "").startswith("update."):
                await updates.async_request_refresh()

    # ---- helpers --------------------------------------------------------

    @staticmethod
    def _notification_id(approval_id: str) -> str:
        return f"mcharbor_approval_{approval_id}"

    def _link(self) -> str:
        base = normalize_url(self._entry.data[CONF_URL])
        return (base + APPROVALS_ROUTE).replace(" ", "%20").replace("(", "%28").replace(")", "%29")

    def _notify(self, item: _Tracked, text: str) -> None:
        persistent_notification.async_create(
            self._hass,
            f"{text}\n\n[{LINK_TEXT}]({self._link()})",
            title=NOTIFICATION_TITLE,
            notification_id=self._notification_id(item.hold.approval_id),
        )

    def _fire(self, item: _Tracked, state: str) -> None:
        self._hass.bus.async_fire(
            EVENT_APPROVAL,
            {
                "approval_id": item.hold.approval_id,
                "state": state,
                "action": item.label,
                "entity_id": item.entity_id,
            },
        )

    @staticmethod
    def _entities_changed(item: _Tracked) -> None:
        if item.coordinator is not None:
            item.coordinator.async_update_listeners()

    def _locate(self, row: Approval) -> tuple[str | None, EnvironmentCoordinator | None]:
        """Entity and coordinator for a stack or container route; (None, None) if unknown."""
        parts = [unquote(p) for p in row.path.split("/") if p]
        if len(parts) < 3 or parts[0] != "api":
            return None, None
        kind, ref = parts[1], parts[2]
        iid = self._data.instance_id
        for env_id, coordinator in self._data.environments.items():
            snapshot = coordinator.data
            if snapshot is None:
                continue
            if kind == "stacks" and ref in snapshot.stacks:
                unique_id = f"{iid}_stack_{ref}_running"
            elif kind == "containers":
                if row.environment_id is not None and row.environment_id != env_id:
                    continue
                name = next((n for n, c in snapshot.containers.items() if c.id == ref), None)
                if name is None:
                    continue
                unique_id = f"{iid}_{env_id}_container_{name}_running"
            else:
                continue
            entity_id = er.async_get(self._hass).async_get_entity_id("switch", DOMAIN, unique_id)
            return entity_id, coordinator
        return None, None
