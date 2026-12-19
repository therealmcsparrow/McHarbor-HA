"""Who started an automation or script: a small, bounded memory of service-call contexts.

An automation or script runs without a user, so the admin-only actions cannot tell an
administrator's automation from one a non-admin has just triggered. Home Assistant's
`Context` carries `parent_id` but has no lookup by id, so this module remembers, for the
calls that can start something, which user made them and which context they came from.
`origin_user_id` then walks `parent_id` back to the user.

What is remembered: the contexts of `call_service`, `automation_triggered` and
`script_started` events, but only those with a user, or whose parent is already remembered.
A time or state trigger never enters the map, so the map stays small.

The map is kept per Home Assistant, not per config entry: the services and the context
chains are global to Home Assistant, and one listener set serves every entry. Entries share
it by count; the last one to unload removes the listeners and the map.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

EVENT_AUTOMATION_TRIGGERED = "automation_triggered"
EVENT_SCRIPT_STARTED = "script_started"
_EVENTS = (EVENT_CALL_SERVICE, EVENT_AUTOMATION_TRIGGERED, EVENT_SCRIPT_STARTED)

# A script may wait (`delay`, `wait_template`) before it approves, so entries live long.
# After MAX_AGE the chain is no longer known, and the call is allowed as an unknown origin.
MAX_CONTEXTS = 1024
MAX_AGE = 3600.0
# Chains are short (user, script, automation, ...); a longer walk is treated as unknown.
MAX_HOPS = 16


class OriginTracker:
    """Context id -> (user id, parent id, last seen); bounded by size and age."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_size: int = MAX_CONTEXTS,
        max_age: float = MAX_AGE,
    ) -> None:
        self._clock = clock
        self._max_size = max_size
        self._max_age = max_age
        # Ordered by last touch, oldest first.
        self._seen: OrderedDict[str, tuple[str | None, str | None, float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._seen)

    def _expire(self, now: float) -> None:
        while self._seen:
            first = next(iter(self._seen.values()))
            if now - first[2] <= self._max_age:
                break
            self._seen.popitem(last=False)

    def note(self, context: Context) -> None:
        """Remember a context that has a user, or descends from one we remember."""
        now = self._clock()
        self._expire(now)
        if context.user_id is None and context.parent_id not in self._seen:
            return
        self._seen[context.id] = (context.user_id, context.parent_id, now)
        self._seen.move_to_end(context.id)
        while len(self._seen) > self._max_size:
            self._seen.popitem(last=False)

    def origin_user_id(self, context: Context) -> str | None:
        """The user a call with no user descends from, or None if it cannot be traced.

        None means unknown, which is not proof that no user started it: the trigger may be
        a clock or a sensor, or the chain may be older than the map remembers.
        """
        if context.user_id is not None:
            return context.user_id
        self._expire(self._clock())
        parent = context.parent_id
        for _ in range(MAX_HOPS):
            record = self._seen.get(parent) if parent is not None else None
            if record is None:
                return None
            if record[0] is not None:
                return record[0]
            parent = record[1]
        return None


@dataclass
class _Running:
    tracker: OriginTracker
    unsubs: list[CALLBACK_TYPE] = field(default_factory=list)
    users: int = 0


_RUNNING: HassKey[_Running] = HassKey(f"{DOMAIN}_origin")


@callback
def async_track_origins(hass: HomeAssistant) -> CALLBACK_TYPE:
    """Start remembering contexts (once per Home Assistant); returns the release function."""
    running = hass.data.get(_RUNNING)
    if running is None:
        tracker = OriginTracker()

        @callback
        def on_event(event: Event) -> None:
            tracker.note(event.context)

        running = _Running(tracker, [hass.bus.async_listen(name, on_event) for name in _EVENTS])
        hass.data[_RUNNING] = running
    running.users += 1
    released = False

    @callback
    def release() -> None:
        nonlocal released
        if released:
            return
        released = True
        running.users -= 1
        if running.users <= 0:
            for unsub in running.unsubs:
                unsub()
            running.unsubs.clear()
            if hass.data.get(_RUNNING) is running:
                del hass.data[_RUNNING]

    return release


def origin_user_id(hass: HomeAssistant, context: Context) -> str | None:
    """The user behind a call with no user; None if unknown or nothing is tracking."""
    running = hass.data.get(_RUNNING)
    return running.tracker.origin_user_id(context) if running is not None else None
