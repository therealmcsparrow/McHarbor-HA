"""Approval requests of the whole instance (feature `approvals`, read only).

Separate from `approvals.py`, which keeps following the actions Home Assistant itself held.
This coordinator lists every pending request and announces how each one ends, for the event
entity. It never decides or executes anything.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .api.client import McHarborClient
from .api.errors import McHarborAuthError, McHarborError
from .api.models import Approval
from .const import APPROVAL_POLL_INTERVAL, DOMAIN
from .polling import FeatureCoordinator

_LOGGER = logging.getLogger(__name__)

REQUESTED = "requested"

# McHarbor's status constants (`approvals/model.go`) that become an event type. The others
# (`pending`, `executing`, and anything the server may add) are never fired.
STATUS_EVENTS: dict[str, str] = {
    "approved": "approved",
    "denied": "denied",
    "expired": "expired",
    "cancelled": "cancelled",
    "executed": "executed",
}
EVENT_TYPES = [REQUESTED, *STATUS_EVENTS.values()]

_PENDING = "pending"
# A request that is decided but not finished: it is asked about again on the next poll.
_IN_FLIGHT = frozenset({_PENDING, "approved", "executing"})
# Statuses a request can only reach after it was approved.
_PAST_APPROVAL = frozenset({"executing", "executed"})
# Consecutive failed lookups of one request before it is given up.
_MAX_LOOKUP_FAILURES = 5

_STORE_VERSION = 1
# What `last` may be in the store; anything else is dropped on load.
_STORED_LAST = frozenset({_PENDING, "approved"})


def _feed_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, dict[str, str]]]:
    return Store(hass, _STORE_VERSION, f"{DOMAIN}_approvals_feed_{entry_id}")


async def async_remove_feed_store(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the stored open requests of a removed entry."""
    await _feed_store(hass, entry.entry_id).async_remove()


@dataclass
class _Open:
    approval: Approval | None  # None for a request restored from the store
    last: str = _PENDING
    failures: int = 0


class ApprovalsCoordinator(FeatureCoordinator[dict[str, Approval]]):
    """Pending approvals by id, and the transitions of every request seen pending.

    `GET /approvals?status=pending` is read every poll. A request that leaves that list is
    looked up by id until it ends. The first successful read is never announced.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        client: McHarborClient,
        entry: ConfigEntry | None = None,
        env_names: dict[str, str] | None = None,
    ) -> None:
        super().__init__(hass, f"{DOMAIN}_approvals", APPROVAL_POLL_INTERVAL, entry)
        self.client = client
        self._env_names = env_names or {}
        self._open: dict[str, _Open] = {}
        self._seeded = False
        # Not `_listeners`: the base class keeps its update listeners there.
        self._transition_listeners: list[Callable[[Approval, str], None]] = []
        self._gave_up_listeners: list[Callable[[str], None]] = []
        # The open requests, kept so that a reload does not lose an outcome. Ids only.
        self._store = _feed_store(hass, entry.entry_id) if entry is not None else None
        self._stored: dict[str, dict[str, str]] = {}

    async def async_load(self) -> None:
        """Take back the requests that were open before a reload. Call before the first poll."""
        if self._store is None:
            return
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001 - a broken store must not stop the feed
            _LOGGER.warning("Reading the stored approval requests failed (%s)", type(err).__name__)
            return
        rows = stored.get("open") if isinstance(stored, dict) else None
        if not isinstance(rows, dict):
            return
        for approval_id, row in rows.items():
            last = row.get("last") if isinstance(row, dict) else None
            if isinstance(approval_id, str) and approval_id and last in _STORED_LAST:
                self._open[approval_id] = _Open(None, last)
        self._stored = self._snapshot()

    def _snapshot(self) -> dict[str, dict[str, str]]:
        return {i: {"last": o.last} for i, o in self._open.items()}

    async def _save(self) -> None:
        snapshot = self._snapshot()
        if self._store is None or snapshot == self._stored:
            return
        self._stored = snapshot
        try:
            await self._store.async_save({"open": snapshot})
        except Exception as err:  # noqa: BLE001 - polling goes on without the store
            _LOGGER.warning("Storing the open approval requests failed (%s)", type(err).__name__)

    @property
    def pending(self) -> dict[str, Approval]:
        return self.data if self.data is not None else {}

    def environment_name(self, approval: Approval) -> str | None:
        if approval.environment_id is None:
            return None
        return self._env_names.get(approval.environment_id, approval.environment_id)

    def async_add_transition_listener(
        self, listener: Callable[[Approval, str], None]
    ) -> Callable[[], None]:
        """Call `listener(approval, event_type)` for each transition.

        `event_type` is one of EVENT_TYPES. Returns the function that removes the listener.
        """
        self._transition_listeners.append(listener)

        def remove() -> None:
            if listener in self._transition_listeners:
                self._transition_listeners.remove(listener)

        return remove

    def async_add_gave_up_listener(self, listener: Callable[[str], None]) -> Callable[[], None]:
        """Call `listener(approval_id)` when the feed stops asking about a request.

        That happens after repeated failed lookups; no outcome is known, so no transition
        is fired. Returns the function that removes the listener.
        """
        self._gave_up_listeners.append(listener)

        def remove() -> None:
            if listener in self._gave_up_listeners:
                self._gave_up_listeners.remove(listener)

        return remove

    async def _fetch(self) -> dict[str, Approval]:
        try:
            return await self._poll()
        finally:
            await self._save()

    async def _poll(self) -> dict[str, Approval]:
        rows = await self.client.get_approvals(_PENDING)
        pending = {a.id: a for a in rows if a.id}
        announce: list[tuple[Approval, str]] = []
        gave_up: list[str] = []

        for approval_id, approval in pending.items():
            known = self._open.get(approval_id)
            if known is None:
                self._open[approval_id] = _Open(approval)
                if self._seeded:
                    announce.append((approval, REQUESTED))
            else:
                known.approval = approval
                known.failures = 0

        for approval_id in [i for i in self._open if i not in pending]:
            item = self._open[approval_id]
            try:
                current = await self.client.get_approval(approval_id)
            except McHarborAuthError:
                raise
            except McHarborError as err:
                item.failures += 1
                if item.failures >= _MAX_LOOKUP_FAILURES:
                    del self._open[approval_id]
                    gave_up.append(approval_id)
                    _LOGGER.warning(
                        "Giving up on an approval request after %d failed lookups (%s)",
                        item.failures,
                        type(err).__name__,
                    )
                continue
            item.failures = 0
            status = current.status
            if status not in _IN_FLIGHT and status not in STATUS_EVENTS:
                del self._open[approval_id]  # unknown to this release: never fired
                continue
            item.approval = current
            if status in _PAST_APPROVAL and item.last == _PENDING:
                # The poll skipped `approved` (McHarbor goes approved -> executed directly).
                announce.append((current, STATUS_EVENTS["approved"]))
                item.last = "approved"
            if status in STATUS_EVENTS and status != item.last:
                announce.append((current, STATUS_EVENTS[status]))
            if status in _IN_FLIGHT:
                item.last = status if status != "executing" else item.last
            else:
                del self._open[approval_id]

        self._seeded = True
        for approval_id in gave_up:
            for give_up_listener in list(self._gave_up_listeners):
                try:
                    give_up_listener(approval_id)
                except Exception:  # noqa: BLE001 - one listener must not stop the others
                    _LOGGER.exception("An approval listener failed")
        for approval, event_type in announce:
            self._announce(approval, event_type)
        return pending

    def _announce(self, approval: Approval, event_type: str) -> None:
        for listener in list(self._transition_listeners):
            try:
                listener(approval, event_type)
            except Exception:  # noqa: BLE001 - one listener must not stop the others
                _LOGGER.exception("An approval listener failed")

    def _empty(self) -> dict[str, Approval]:
        return {}
