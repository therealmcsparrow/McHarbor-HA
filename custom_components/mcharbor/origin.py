"""Who started an automation or script: a small, bounded memory of event contexts.

An automation or script runs without a user, so the admin-only actions cannot tell an
administrator's automation from one a non-admin has just triggered. Home Assistant's
`Context` carries `parent_id` but has no lookup by id, so this module remembers, for the
events that can start something, which user they came from.

What is remembered: the context of every event (so a phone's webhook event, which any user
may fire, and which an event trigger then takes as the parent of the automation, is
included), but only if it has a user, or its parent is already remembered. A time or state
trigger never enters the map, so the map stays small. Each record holds the origin user,
resolved when the record is added from its parent, so a lookup is one or two dictionary
reads and does not walk a chain. Nothing is walked, and so a chain whose early records are
gone is still known from its later ones.

An automation started by a sentence (a conversation trigger) runs with no context. Its
origin is the user who said it, read from the run's trigger variables; when there is none
(a voice satellite), it is `SENTENCE_ORIGIN`, which is not a user and is never an
administrator.

Bounds: `MAX_AGE` since a record was last seen, and `MAX_CONTEXTS` records. When the size
bound is hit, records nothing descends from (plain calls) go first, then the oldest chain
records. If any record is dropped by size before its age limit, its origin is remembered
until that record would have expired (`lost_origins`); the gate refuses a call it cannot
trace while a lost origin is not an active administrator. A plain record counts: it may be
the parent of a run (a state toggle watched with `for:`) or a sentence run that waits.

The map is kept per Home Assistant, from `async_setup` until Home Assistant stops, not per
config entry: the services and the context chains are global to Home Assistant.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, MATCH_ALL
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

try:
    from homeassistant.helpers.trace import variables_cv
except ImportError:  # Home Assistant moved it: do not fail to load, fail closed instead
    variables_cv = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

EVENT_AUTOMATION_TRIGGERED = "automation_triggered"

# Not a Home Assistant user id (those are 32 hex digits): the origin of a run that a
# sentence started.
SENTENCE_ORIGIN = "assist"

# A script may wait (`delay`, `wait_template`) before it approves, so entries live long.
# After MAX_AGE the chain is no longer known, and the call is allowed as an unknown origin.
MAX_CONTEXTS = 4096
MAX_AGE = 3600.0

# origin user id, last seen
_Record = tuple[str, float]


class OriginTracker:
    """Context id -> (origin user id, last seen); bounded by size and age.

    Two maps, each ordered by last touch (oldest first): `_plain` for records nothing
    descends from and that have no parent, `_chain` for the others.
    """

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
        self._plain: OrderedDict[str, _Record] = OrderedDict()
        self._chain: OrderedDict[str, _Record] = OrderedDict()
        # origin -> when the last record of it that was dropped by size would have expired
        self._lost: dict[str, float] = {}
        self._warned = False

    def __len__(self) -> int:
        return len(self._plain) + len(self._chain)

    def _expire(self, now: float) -> None:
        for records in (self._plain, self._chain):
            while records:
                first = next(iter(records.values()))
                if now - first[1] <= self._max_age:
                    break
                records.popitem(last=False)
        if self._lost:
            self._lost = {origin: end for origin, end in self._lost.items() if end > now}
            if not self._lost:
                self._warned = False

    def _get(self, context_id: str | None) -> _Record | None:
        if context_id is None:
            return None
        return self._chain.get(context_id) or self._plain.get(context_id)

    def _drop(self, records: OrderedDict[str, _Record], now: float) -> None:
        """Drop the oldest record by size; if it has not expired, its origin is lost.

        A plain record counts too: a state toggle a user made that an automation watches
        with `for:` is the parent of the run, and a sentence run that waits in `delay` or
        `wait` is stored plain. The tracker does not know who is an administrator, so the
        gate decides: it refuses only when a lost origin is not an active administrator.
        """
        _, (origin, seen) = records.popitem(last=False)
        end = seen + self._max_age
        if end > now:
            self._lost[origin] = max(self._lost.get(origin, 0.0), end)

    def note(self, context: Context, *, sentence: bool | str | None = None) -> None:
        """Remember a context that has a user, or descends from one we remember.

        `sentence` marks the context of an automation that a sentence started: the id of
        the user who said it, or True (or `assist`) when the speaker is unknown. This runs
        for every event in Home Assistant, so the common case (no user, nothing known)
        returns after a few dictionary reads.
        """
        context_id = context.id
        parent_id = context.parent_id
        plain = self._plain
        chain = self._chain
        if (
            context.user_id is None
            and not sentence
            and context_id not in plain
            and context_id not in chain
            and (parent_id is None or (parent_id not in plain and parent_id not in chain))
        ):
            return
        now = self._clock()
        self._expire(now)
        known = self._get(context_id)
        parent = self._get(parent_id)
        origin = (
            (known[0] if known else None)
            or context.user_id
            or (parent[0] if parent else None)
            or (sentence if isinstance(sentence, str) else SENTENCE_ORIGIN if sentence else None)
        )
        if origin is None:
            return
        if parent is not None and parent_id in plain:
            # Something now descends from it: it is part of a chain, and is not dropped
            # before the plain calls. Moving it gives it a fresh last-seen time.
            del plain[parent_id]
            chain[parent_id] = (parent[0], now)
        is_chain = parent_id is not None or context_id in chain
        plain.pop(context_id, None)
        chain.pop(context_id, None)
        (chain if is_chain else plain)[context_id] = (origin, now)
        while len(plain) + len(chain) > self._max_size:
            if plain and (len(plain) > 1 or context_id not in plain):
                self._drop(plain, now)
            elif chain:
                self._drop(chain, now)
            else:
                break

    def origin_user_id(self, context: Context) -> str | None:
        """The user a call with no user descends from, or None if it cannot be traced.

        Looks at the context itself, then its parent. None means unknown, which is not
        proof that no user started it: the trigger may be a clock or a sensor, or its records
        may be older than the map remembers or have been dropped (see `lost_origins`).
        """
        if context.user_id is not None:
            return context.user_id
        self._expire(self._clock())
        record = self._get(context.id) or self._get(context.parent_id)
        return record[0] if record is not None else None

    def lost_origins(self) -> set[str]:
        """Origins of records dropped by size that would not have expired yet."""
        self._expire(self._clock())
        return set(self._lost)

    def take_warning(self) -> bool:
        """True once per period in which `lost_origins` is not empty."""
        if self._warned:
            return False
        self._warned = True
        return True


class _Running:
    def __init__(self) -> None:
        self.tracker = OriginTracker()


_RUNNING: HassKey[_Running] = HassKey(f"{DOMAIN}_origin")


def _sentence_origin() -> str | None:
    """The origin of the automation run a conversation (sentence) trigger started, or None.

    That trigger passes no context. It puts `trigger.platform == "conversation"` into the
    run's variables, which Home Assistant keeps in a context variable while it runs, with
    the conversation's context under `trigger.user_input.context`. Its `user_id` is the
    user who typed or spoke the sentence, set by Home Assistant from the logged-in user
    (the Assist dialog, the companion app). A voice satellite has no user: then the origin
    is `assist`, which the gate refuses because the speaker is not known.

    Fallback when `variables_cv` cannot be imported (Home Assistant moved it): a sentence
    run cannot be told from other runs, so every automation run with no parent context
    counts as a sentence (`assist`) and is refused. This fails closed: an untraced
    automation run, such as one a time trigger started, is refused too, rather than
    letting a sentence run through. The caller has already checked that the run has no
    user and no parent.
    """
    if variables_cv is None:
        return SENTENCE_ORIGIN
    variables = variables_cv.get()
    trigger = variables.get("trigger") if variables else None
    if not isinstance(trigger, Mapping) or trigger.get("platform") != "conversation":
        return None
    user_input = trigger.get("user_input")
    context = user_input.get("context") if isinstance(user_input, Mapping) else None
    speaker = context.get("user_id") if isinstance(context, Mapping) else None
    return speaker if isinstance(speaker, str) and speaker else SENTENCE_ORIGIN


@callback
def async_track_origins(hass: HomeAssistant) -> None:
    """Start remembering contexts, once per Home Assistant, until it stops."""
    if _RUNNING in hass.data:
        return
    running = _Running()
    hass.data[_RUNNING] = running
    if variables_cv is None:
        _LOGGER.warning(
            "Cannot tell which automation runs a sentence started (Home Assistant no longer "
            "provides helpers.trace.variables_cv). Admin-only actions from automation runs "
            "with no parent context are refused until McHarbor is updated"
        )

    @callback
    def on_event(event: Event) -> None:
        context = event.context
        sentence = (
            _sentence_origin()
            if event.event_type == EVENT_AUTOMATION_TRIGGERED
            and context.user_id is None
            and context.parent_id is None
            else None
        )
        running.tracker.note(context, sentence=sentence)

    unsub = hass.bus.async_listen(MATCH_ALL, on_event)

    @callback
    def stop(_event: Event) -> None:
        unsub()
        if hass.data.get(_RUNNING) is running:
            del hass.data[_RUNNING]

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop)


def origin_user_id(hass: HomeAssistant, context: Context) -> str | None:
    """The user behind a call with no user; None if unknown or nothing is tracking."""
    running = hass.data.get(_RUNNING)
    return running.tracker.origin_user_id(context) if running is not None else None


def lost_origins(hass: HomeAssistant) -> set[str]:
    """Origins of records that were dropped by size and would not have expired yet."""
    running = hass.data.get(_RUNNING)
    return running.tracker.lost_origins() if running is not None else set()


def warn_lost_origin(hass: HomeAssistant, origin: str) -> None:
    """Log, once per period, that an untraced call was refused because a record was lost."""
    running = hass.data.get(_RUNNING)
    if running is not None and running.tracker.take_warning():
        _LOGGER.warning(
            "Refusing an admin-only action from an untraced automation: the memory of who "
            "started automations was full and dropped an action of a non-administrator (%s). "
            "Untraced calls are refused until an hour after the last dropped action",
            "a sentence" if origin == SENTENCE_ORIGIN else "a user",
        )
