"""Phone notifications with buttons: Approve, Deny, Acknowledge and Install.

A button's action id is `MCHARBOR_<VERB>_<token>`. The token is single-use, lives in memory
only and is checked before anything else (see tokens.py). A tap is never trusted by itself:
it runs through `services.async_run_verb`, the same code as the actions, so the identity,
feature, admin and "still pending" checks are the ones the actions have.

Every refusal is silent for the phone (nothing changes on it) and leaves one audit event.
Nothing here logs a token, an action id or the API key.
"""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .actions import MANAGED_STACK
from .api.models import Approval
from .approvals_feed import REQUESTED
from .audit import clean_text, fire_action_event
from .const import (
    ACTION_RESULT_DENIED,
    ACTION_RESULT_DONE,
    ACTION_RESULT_EXPIRED,
    ACTION_RESULT_HELD,
    ACTION_SOURCE_NOTIFICATION,
    CONF_APPROVER_TARGETS,
    CONF_NOTIFY_TARGETS,
    CONF_UNLOCK_APPROVE,
    CONF_UNLOCK_INSTALL,
    DOMAIN,
    IDENTITY_BASIC,
    IDENTITY_ON_BEHALF,
    IDENTITY_PHONE_MAP,
    MAX_OPEN_TOKENS,
)
from .features import can_act, feature_state, scoped_permissions, supports_on_behalf
from .phones import Phone, async_phones
from .services import (
    VERB_ACK,
    VERB_APPROVE,
    VERB_DENY,
    VERB_INSTALL,
    async_run_verb,
    filed_by_a_username,
    identity_mode,
    mapped_user,
)
from .tokens import ActionTokens, Binding

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from . import McHarborData

_LOGGER = logging.getLogger(__name__)

EVENT_TAP = "mobile_app_notification_action"
PREFIX = "MCHARBOR_"
CLEAR = "clear_notification"
DEFAULT_TTL = timedelta(hours=24)

# The word in an action id -> the verb the services know.
_VERB_OF_WORD = {
    "ACK": VERB_ACK,
    "INSTALL": VERB_INSTALL,
    "APPROVE": VERB_APPROVE,
    "DENY": VERB_DENY,
}
_TITLE_OF_WORD = {"ACK": "Acknowledge", "INSTALL": "Install", "APPROVE": "Approve", "DENY": "Deny"}
_DONE_TEXT = {
    "ACK": "Acknowledged",
    "INSTALL": "Installed",
    "APPROVE": "Approved",
    "DENY": "Denied",
}
_TRANSITION_TEXT = {
    "approved": "Approved",
    "denied": "Denied",
    "expired": "Expired",
    "cancelled": "Withdrawn",
    "executed": "Done",
}
_TAG_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_NOTIFY_PREFIX = "notify."


def _tag(*parts: str) -> str:
    return _TAG_UNSAFE.sub("_", "_".join(("mcharbor", *parts)))[:100]


def _safe(value: object, limit: int) -> str:
    """Text somebody else controls: one line, with `<`, `>` and `&` escaped."""
    return html.escape(clean_text(value, limit) or "", quote=False)


def _plain(tag: str) -> dict[str, Any]:
    """The data of a notification that replaces another one: same tag, no buttons."""
    return {"tag": tag, "visibility": "private"}


def _expiry(own: datetime | None, now: datetime) -> datetime:
    """When a token ends: the request's own end, but never later than a day from now."""
    cap = now + DEFAULT_TTL
    return min(own, cap) if own is not None else cap


def _tap_tags(data: Mapping[str, Any]) -> list[str]:
    """The tag(s) the phone sent back: Android in `tag`, iOS in `action_data`."""
    found: list[str] = []
    value = data.get("tag")
    if isinstance(value, str):
        found.append(value)
    extra = data.get("action_data")
    if isinstance(extra, Mapping) and isinstance(extra.get("tag"), str):
        found.append(extra["tag"])
    return found


class NotifyActions:
    """The notifications of one config entry, and the taps on their buttons."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, data: McHarborData) -> None:
        self._hass = hass
        self._entry = entry
        self._data = data
        self.tokens = ActionTokens(MAX_OPEN_TOKENS)  # memory only: a restart ends every button
        self._unsubs: list[Callable[[], None]] = []
        self._seen_updates: dict[str, set[tuple[str, str, str | None]]] = {}
        self._seeded: set[str] = set()  # environments whose first update check was seen

    # ---- which parts are on ------------------------------------------------------

    def _on(self, key: str) -> bool:
        return feature_state(key, self._data.permissions, self._entry.options).on

    @property
    def wanted(self) -> bool:
        return any(self._on(k) for k in ("notify_updates", "notify_alerts", "notify_approvals"))

    def start(self) -> None:
        data = self._data
        if self._on("notify_alerts") and data.alerts is not None:
            self._unsubs.append(data.alerts.async_add_transition_listener(self._on_alert))
        if self._on("notify_approvals") and data.approvals_feed is not None:
            self._unsubs.append(data.approvals_feed.async_add_transition_listener(self._on_approval))
            self._unsubs.append(data.approvals_feed.async_add_gave_up_listener(self._on_gave_up))
        if self._on("notify_updates"):
            for env_id, coordinator in data.updates.items():
                self._seen_updates[env_id] = set()
                self._unsubs.append(coordinator.async_add_listener(self._update_listener(env_id)))

    def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self.tokens = ActionTokens(MAX_OPEN_TOKENS)

    # ---- sending -----------------------------------------------------------------

    def _targets(self, option: str) -> list[str]:
        raw = self._entry.options.get(option)
        if not isinstance(raw, (list, tuple)):
            return []
        found: list[str] = []
        for item in raw:
            if isinstance(item, str) and item.startswith(_NOTIFY_PREFIX) and item not in found:
                found.append(item)
        return found

    def _phone(self, target: str) -> tuple[bool, Phone | None]:
        """(usable, phone): a name shared by two phones is not usable at all."""
        found = [p for p in async_phones(self._hass) if p.target == target]
        if len(found) > 1:
            _LOGGER.warning(
                "The notify name %s is shared by two phones; nothing is sent to it", target
            )
            return False, None
        return True, found[0] if found else None

    async def _is_admin(self, phone: Phone | None) -> bool:
        """The phone's user is an active administrator: the only user a button is made for."""
        if phone is None or not phone.user_id:
            return False
        user = await self._hass.auth.async_get_user(phone.user_id)
        return user is not None and user.is_active and user.is_admin

    async def _send(
        self, target: str, message: str, title: str | None, data: dict[str, Any]
    ) -> None:
        payload: dict[str, Any] = {"message": message, "data": data}
        if title:
            payload["title"] = title
        try:
            await self._hass.services.async_call(
                "notify", target.removeprefix(_NOTIFY_PREFIX), payload, blocking=True
            )
        except Exception as err:  # noqa: BLE001 - a phone that cannot be reached is not an error
            _LOGGER.debug("A notification could not be sent (%s)", type(err).__name__)

    def _button(
        self,
        word: str,
        object_id: str,
        tag: str,
        phone: Phone,
        expires_at: datetime,
        target: str,
        label: str,
        unlock: bool,
    ) -> dict[str, Any]:
        assert phone.user_id
        token = self.tokens.mint(
            word,
            self._entry.entry_id,
            object_id,
            tag,
            frozenset({phone.user_id}),
            expires_at,
            device=target,
            label=label,
            phone_entry_id=phone.entry_id,
        )
        return {
            "action": f"{PREFIX}{word}_{token}",
            "title": _TITLE_OF_WORD[word],
            "authenticationRequired": unlock,
        }

    def _unlock(self, option: str) -> bool:
        value = self._entry.options.get(option, True)
        return value if isinstance(value, bool) else True

    @staticmethod
    def _body(tag: str, buttons: list[dict[str, Any]]) -> dict[str, Any]:
        # `visibility: private` hides the text on an Android lock screen.
        body: dict[str, Any] = {"tag": tag, "action_data": {"tag": tag}, "visibility": "private"}
        if buttons:
            body["actions"] = buttons
        return body

    def _later(self, coro: Any, name: str) -> None:
        self._entry.async_create_task(self._hass, coro, name)

    # ---- alerts ------------------------------------------------------------------

    @callback
    def _on_alert(self, alert: Any, state: str) -> None:
        if state != "firing":
            self.tokens.revoke(_tag("alert", alert.id))  # now, not when the task runs
        self._later(self._announce_alert(alert, state), f"{DOMAIN}_notify_alert")

    def _event_entity(self, unique_id: str) -> str | None:
        return er.async_get(self._hass).async_get_entity_id("event", DOMAIN, unique_id)

    async def _announce_alert(self, alert: Any, state: str) -> None:
        if not self._on("notify_alerts"):
            return
        tag = _tag("alert", alert.id)
        if state != "firing":
            for target in self._targets(CONF_NOTIFY_TARGETS):
                await self._send(target, CLEAR, None, {"tag": tag})
            return
        env_id = alert.environment_id
        can_ack = bool(
            alert.alert_id
            and env_id
            and alert.subject_id
            and env_id in self._data.environments
            and can_act(
                feature_state(
                    "alert_ack",
                    scoped_permissions(self._data.permissions, env_id),
                    self._entry.options,
                )
            )
            and self._event_entity(f"{self._data.instance_id}_{env_id}_alerts")
        )
        expires = _expiry(None, dt_util.utcnow())
        where = _safe(alert.subject_name, 100)
        text = _safe(alert.message, 200)
        message = " - ".join(p for p in (where, text) if p) or "An alert is firing"
        title = f"{_safe(alert.alert_name, 100) or 'Alert'} ({_safe(alert.severity, 30)})"
        self.tokens.prune(dt_util.utcnow())
        for target in self._targets(CONF_NOTIFY_TARGETS):
            usable, phone = self._phone(target)
            if not usable:
                continue
            buttons: list[dict[str, Any]] = []
            if can_ack and phone is not None and await self._is_admin(phone):
                buttons.append(
                    self._button(
                        "ACK", alert.id, tag, phone, expires, target,
                        _safe(alert.alert_name, 100) or "alert", True,
                    )
                )
            await self._send(target, message, title, self._body(tag, buttons))

    # ---- updates -----------------------------------------------------------------

    def _update_listener(self, env_id: str) -> Callable[[], None]:
        @callback
        def listener() -> None:
            self._on_updates(env_id)

        return listener

    def _on_updates(self, env_id: str) -> None:
        coordinator = self._data.updates.get(env_id)
        found = coordinator.data if coordinator is not None else None
        if found is None:
            return
        current: dict[tuple[str, str, str | None], str] = {}
        for kind, items in (("container", found.containers), ("stack", found.stacks)):
            for name, info in items.items():
                if info.update_available and not info.error:
                    current[(kind, name, info.remote)] = name
        seen = self._seen_updates.get(env_id)
        if seen is None:
            return
        first = env_id not in self._seeded
        new = [key for key in current if key not in seen]
        seen.clear()
        seen.update(current)
        if first:
            self._seeded.add(env_id)
            return  # the first check is never announced
        for kind, name, _remote in new:
            self._later(self._announce_update(env_id, kind, name), f"{DOMAIN}_notify_update")

    def _update_entity(self, env_id: str, kind: str, name: str) -> str | None:
        iid = self._data.instance_id
        unique = (
            f"{iid}_{env_id}_container_{name}_update"
            if kind == "container"
            else f"{iid}_stack_{name}_update"
        )
        registry = er.async_get(self._hass)
        entity_id = registry.async_get_entity_id("update", DOMAIN, unique)
        reg = registry.async_get(entity_id) if entity_id else None
        if reg is None or reg.disabled_by is not None:
            return None
        return entity_id

    def _may_install(self, env_id: str, kind: str, name: str) -> bool:
        feature = "container_control" if kind == "container" else "stack_control"
        scoped = scoped_permissions(self._data.permissions, env_id)
        if not can_act(feature_state(feature, scoped, self._entry.options)):
            return False
        coordinator = self._data.environments.get(env_id)
        snapshot = coordinator.data if coordinator is not None else None
        if snapshot is None:
            return False
        if kind == "container":
            item = snapshot.containers.get(name)
            return item is not None and not item.protected
        stack = snapshot.stacks.get(name)
        return stack is not None and not stack.protected and stack.type == MANAGED_STACK

    async def _announce_update(self, env_id: str, kind: str, name: str) -> None:
        if not self._on("notify_updates"):
            return
        entity_id = self._update_entity(env_id, kind, name)
        env = self._data.environment_info.get(env_id)
        env_name = (env.name if env is not None else None) or env_id
        tag = _tag("update", env_id, kind, name)
        message = f"{_safe(name, 100)} ({_safe(env_name, 100)}) has an update."
        expires = _expiry(None, dt_util.utcnow())
        offer = entity_id is not None and self._may_install(env_id, kind, name)
        self.tokens.prune(dt_util.utcnow())
        for target in self._targets(CONF_NOTIFY_TARGETS):
            usable, phone = self._phone(target)
            if not usable:
                continue
            buttons: list[dict[str, Any]] = []
            if offer and entity_id and phone is not None and await self._is_admin(phone):
                buttons.append(
                    self._button(
                        "INSTALL", entity_id, tag, phone, expires, target,
                        _safe(name, 100) or "update", self._unlock(CONF_UNLOCK_INSTALL),
                    )
                )
            await self._send(target, message, "McHarbor update", self._body(tag, buttons))

    # ---- approvals ---------------------------------------------------------------

    @callback
    def _on_approval(self, approval: Approval, event_type: str) -> None:
        if event_type != REQUESTED:
            self.tokens.revoke(_tag("approval", approval.id))  # it left the open state
        self._later(self._announce_approval(approval, event_type), f"{DOMAIN}_notify_approval")

    @callback
    def _on_gave_up(self, approval_id: str) -> None:
        """The feed no longer follows this request: its buttons must not outlive that."""
        self.tokens.revoke(_tag("approval", approval_id))

    def _approve_shown(self, approval: Approval, user_id: str, target: str) -> tuple[bool, bool]:
        """(approve, deny) buttons for this phone, judged as the tap will judge them."""
        perms = self._data.permissions
        options = self._entry.options
        deny = self._on("approvals") and perms.has("approvals.decide")
        approve = can_act(feature_state("approve", perms, options))
        mode = identity_mode(options)
        if mode != IDENTITY_BASIC:
            if mode == IDENTITY_ON_BEHALF and not supports_on_behalf(perms):
                approve = False
            try:
                mapped = mapped_user(self._hass, options, user_id, target)
            except HomeAssistantError:
                return False, False  # the tap would be refused: show nothing to press
            if mapped.lower() == approval.requester_name.strip().lower():
                approve = False
            if mode == IDENTITY_PHONE_MAP and not filed_by_a_username(approval):
                approve = False
        return approve, deny

    async def _announce_approval(self, approval: Approval, event_type: str) -> None:
        if not self._on("notify_approvals"):
            return
        tag = _tag("approval", approval.id)
        name = _safe(approval.resource_name, 100) or "request"
        if event_type != REQUESTED:
            text = _TRANSITION_TEXT.get(event_type)
            if text is None:
                return
            for target in self._targets(CONF_APPROVER_TARGETS):
                await self._send(target, f"{text}: {name}", None, _plain(tag))
            return
        now = dt_util.utcnow()
        expires = _expiry(approval.expires_at, now)
        who = _safe(approval.requester_name, 100) or "Someone"
        action = _safe(f"{approval.method} {approval.path}", 150)
        message = f"{who} asks to run {action} on {name}".replace("  ", " ")
        self.tokens.prune(now)
        for target in self._targets(CONF_APPROVER_TARGETS):
            usable, phone = self._phone(target)
            if not usable:
                continue
            buttons: list[dict[str, Any]] = []
            open_now = expires > now and await self._is_admin(phone)
            if phone is not None and phone.user_id and open_now:
                approve, deny = self._approve_shown(approval, phone.user_id, target)
                unlock = self._unlock(CONF_UNLOCK_APPROVE)
                if approve:
                    buttons.append(
                        self._button(
                            "APPROVE", approval.id, tag, phone, expires, target, name, unlock
                        )
                    )
                if deny:
                    buttons.append(
                        self._button(
                            "DENY", approval.id, tag, phone, expires, target, name, unlock
                        )
                    )
            await self._send(target, message, "McHarbor approval", self._body(tag, buttons))

    # ---- a tap -------------------------------------------------------------------

    def _entity_of(self, word: str, binding: Binding) -> str | None:
        """The entity a run of this button would name, found without asking the server."""
        data = self._data
        if word == "INSTALL":
            return binding.object_id
        if word == "ACK":
            event = (data.alerts.data or {}).get(binding.object_id) if data.alerts else None
            if event is None or not event.environment_id:
                return None
            return self._event_entity(f"{data.instance_id}_{event.environment_id}_alerts")
        return self._event_entity(f"{data.instance_id}_approvals")

    def _audit(
        self,
        binding: Binding | None,
        word: str,
        result: str,
        event: Event,
        user_name: str | None,
        target: str | None = None,
        obj: str | None = None,
    ) -> None:
        if target is None and binding is not None and word in _VERB_OF_WORD:
            # The entity, as `async_run_verb` names it; the McHarbor object id only if none exists.
            target = self._entity_of(word, binding)
        fire_action_event(
            self._hass,
            action=_VERB_OF_WORD.get(word, "unknown"),
            source=ACTION_SOURCE_NOTIFICATION,
            entry_id=binding.entry_id if binding is not None else None,
            target=target or (binding.object_id if binding is not None else ""),
            object=obj,
            result=result,
            user_id=event.context.user_id,
            user_name=user_name,
            device=binding.device if binding is not None else None,
        )

    async def tap(
        self, event: Event, word: str, binding: Binding, *, expired: bool = False
    ) -> None:
        """One button was tapped; `binding` is the token's, already spent."""
        hass = self._hass
        user_id = event.context.user_id
        user = await hass.auth.async_get_user(user_id) if user_id else None
        user_name = user.name if user is not None else None

        def refuse(reason: str) -> None:
            _LOGGER.debug("A notification button was refused (%s)", reason)
            self._audit(binding, word, ACTION_RESULT_DENIED, event, user_name)

        if expired:
            return refuse("the button has expired")
        if binding.verb != word or word not in _VERB_OF_WORD:
            return refuse("wrong action")
        tags = _tap_tags(event.data)
        if not tags or any(t != binding.tag for t in tags):
            return refuse("wrong notification")
        if user_id is None or user_id not in binding.allowed_users:
            return refuse("not this phone's user")
        if user is None or not user.is_active or not user.is_admin:
            return refuse("not an administrator")
        # The phone is the entry the button was minted for, not whoever carries its name now.
        phone = next((p for p in async_phones(hass) if p.entry_id == binding.phone_entry_id), None)
        if (
            phone is None
            or phone.user_id != user_id
            or phone.target != binding.device
            or sum(1 for p in async_phones(hass) if p.target == phone.target) != 1
        ):
            return refuse("the phone is not the one the button was sent to")
        target = phone.target

        verb = _VERB_OF_WORD[word]
        label = binding.label or "request"
        try:
            entity_id, data = await self._prepare(word, binding)
        except _Gone:
            self._audit(binding, word, ACTION_RESULT_EXPIRED, event, user_name)
            await self._outcome(binding, target, f"No longer open: {label}")
            return

        try:
            result = await async_run_verb(
                hass,
                verb,
                entity_id,
                data,
                context=event.context,
                source=ACTION_SOURCE_NOTIFICATION,
                device=target,
            )
        except Unauthorized:
            return  # the verb path has already audited it
        except HomeAssistantError:
            await self._outcome(binding, target, f"Could not {_DONE_TEXT[word].lower()}: {label}")
            return
        except Exception as err:  # noqa: BLE001 - audited by the verb path; never loud
            _LOGGER.debug("A notification button failed (%s)", type(err).__name__)
            return
        if result == ACTION_RESULT_DONE:
            await self._outcome(binding, target, f"{_DONE_TEXT[word]}: {label}")
        elif result == ACTION_RESULT_HELD:
            await self._outcome(binding, target, f"Waiting for approval: {label}")

    async def _prepare(self, word: str, binding: Binding) -> tuple[str, dict[str, Any]]:
        """Check the live state again; the entity and data the verb needs. Raises _Gone."""
        data = self._data
        if word == "INSTALL":
            return binding.object_id, {}
        if word == "ACK":
            alerts = data.alerts
            if alerts is None:
                raise _Gone
            await alerts.async_refresh()
            event = (alerts.data or {}).get(binding.object_id)
            if event is None or not event.environment_id:
                raise _Gone
            entity_id = self._event_entity(f"{data.instance_id}_{event.environment_id}_alerts")
            if entity_id is None:
                raise _Gone
            return entity_id, {"alert": binding.object_id}
        feed = data.approvals_feed
        if feed is None:
            raise _Gone
        await feed.async_refresh()
        if binding.object_id not in feed.pending:
            raise _Gone
        entity_id = self._event_entity(f"{data.instance_id}_approvals")
        if entity_id is None:
            raise _Gone
        return entity_id, {"approval": binding.object_id}

    async def _outcome(self, binding: Binding, target: str, message: str) -> None:
        """Replace the notification on the phone that was tapped (the same tag).

        `target` is the current notify name of the bound phone entry, checked at the tap.
        """
        text = clean_text(message, 200) or ""
        await self._send(target, text, None, _plain(binding.tag))


class _Gone(Exception):
    """The alert, request or update is no longer there."""


@callback
def async_setup_listener(hass: HomeAssistant) -> None:
    """Listen for taps once for Home Assistant; each entry's tokens are its own."""

    @callback
    def on_tap(event: Event) -> None:
        action = event.data.get("action")
        if not isinstance(action, str) or not action.startswith(PREFIX):
            return
        word, _, token = action[len(PREFIX) :].partition("_")
        now = dt_util.utcnow()
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            notify = getattr(entry.runtime_data, "notify", None)
            if notify is None:
                continue
            binding, expired = notify.tokens.take(token, now)  # first: spent here
            if binding is not None:
                # A known token that ran out is refused in `tap`, with its audit event.
                entry.async_create_task(
                    hass, notify.tap(event, word, binding, expired=expired), f"{DOMAIN}_tap"
                )
                return
        # Forged, used or unknown: nothing changes and nothing is audited; a forged tap
        # belongs to no entry. The word is not logged: it comes from the sender.
        _LOGGER.debug("A notification button was refused (unknown token)")

    hass.bus.async_listen(EVENT_TAP, on_tap)
