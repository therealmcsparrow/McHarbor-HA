"""The five actions: container and stack control, alert acknowledge, approve and deny.

Every call goes through `async_run_verb`, which the phone buttons of a notification reuse.
It checks, in this order: the data, the target, who may call, the feature, the object, the
identity. Then it calls McHarbor once, and fires exactly one `mcharbor_action` event.

Nothing here trusts a user name from the service data: the person behind an approve or
deny is the Home Assistant user of the call, looked up through their phones (option
`phone_map`). The schemas have no field for a user.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

from .actions import PERM_CONTAINERS, PERM_STACKS, action_failed, run_action
from .api.errors import McHarborApiError, McHarborError, McHarborPermissionError
from .audit import clean_text, fire_action_event
from .const import (
    ACTION_RESULT_DENIED,
    ACTION_RESULT_DONE,
    ACTION_RESULT_FAILED,
    ACTION_RESULT_HELD,
    ACTION_SOURCE_SERVICE,
    CONF_APPROVAL_IDENTITY,
    CONF_PHONE_MAP,
    DOMAIN,
    IDENTITY_BASIC,
    IDENTITY_MODES,
    IDENTITY_ON_BEHALF,
    IDENTITY_PHONE_MAP,
)
from .features import can_act, feature_state, scoped_permissions, supports_on_behalf

if TYPE_CHECKING:
    from . import McHarborData

_LOGGER = logging.getLogger(__name__)

VERB_CONTAINER = "container_action"
VERB_STACK = "stack_action"
VERB_ACK = "acknowledge_alert"
VERB_APPROVE = "approve"
VERB_DENY = "deny"
VERBS = (VERB_CONTAINER, VERB_STACK, VERB_ACK, VERB_APPROVE, VERB_DENY)

MAX_ID_LEN = 128
MAX_NOTE_LEN = 500
MAX_NAME_LEN = 100
AUTOMATION = "automation"
NOTE_PREFIX = "Home Assistant: "

KIND_CONTAINER = "container"
KIND_STACK = "stack"
KIND_ALERTS = "alerts"
KIND_APPROVALS = "approvals"
_KIND_OF_VERB = {
    VERB_CONTAINER: KIND_CONTAINER,
    VERB_STACK: KIND_STACK,
    VERB_ACK: KIND_ALERTS,
    VERB_APPROVE: KIND_APPROVALS,
    VERB_DENY: KIND_APPROVALS,
}
_ADMIN_VERBS = frozenset({VERB_ACK, VERB_APPROVE, VERB_DENY})

# Refusals by policy or by McHarbor's rules; the audit calls them "denied".
_DENIED_KEYS = frozenset(
    {
        "permission_denied",
        "feature_unavailable",
        "identity_unmapped",
        "identity_ambiguous",
        "separation_of_duties",
        "on_behalf_rejected",
        "on_behalf_unsupported",
    }
)
# 403 reasons McHarbor names that have their own message.
_REFUSAL_REASONS = frozenset({"separation_of_duties", "on_behalf_rejected"})
_CLOSED_REASONS = frozenset({"not_pending", "already_decided", "expired"})

_ENTITY = vol.All(cv.entity_ids, vol.Length(min=1, max=1))
_ID = vol.All(cv.string, vol.Length(min=1, max=MAX_ID_LEN))
_NOTE = vol.All(cv.string, vol.Length(max=MAX_NOTE_LEN))

# What each verb takes besides the target; no field names a user.
_DATA_SCHEMAS: dict[str, vol.Schema] = {
    VERB_CONTAINER: vol.Schema({vol.Required("action"): vol.In(("start", "stop", "restart"))}),
    VERB_STACK: vol.Schema({vol.Required("action"): vol.In(("up", "stop", "restart"))}),
    VERB_ACK: vol.Schema({vol.Required("alert"): _ID}),
    VERB_APPROVE: vol.Schema({vol.Required("approval"): _ID, vol.Optional("note"): _NOTE}),
    VERB_DENY: vol.Schema({vol.Required("approval"): _ID, vol.Optional("note"): _NOTE}),
}
# What the service call takes: the same, plus exactly one entity (no device or area).
_CALL_SCHEMAS: dict[str, vol.Schema] = {
    verb: schema.extend({vol.Required("entity_id"): _ENTITY})
    for verb, schema in _DATA_SCHEMAS.items()
}


def _refuse(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


@dataclass
class _Target:
    entry_id: str
    data: McHarborData
    options: Mapping[str, Any]
    kind: str
    env_id: str | None = None
    name: str | None = None


@dataclass
class _Audit:
    """What the audit event reports; filled in while the call goes on."""

    entry_id: str | None = None
    object: str | None = None


def _resolve(hass: HomeAssistant, entity_id: str) -> _Target:
    """The McHarbor object an entity stands for; refuses anything else."""
    reg = er.async_get(hass).async_get(entity_id)
    if reg is None or reg.platform != DOMAIN or reg.config_entry_id is None:
        raise _refuse("target_not_mcharbor")
    entry = hass.config_entries.async_get_entry(reg.config_entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        raise _refuse("entry_not_loaded")
    data: McHarborData = entry.runtime_data
    iid = data.instance_id

    if reg.domain == "event":
        if reg.translation_key == "alerts":
            for env_id in data.environments:
                if reg.unique_id == f"{iid}_{env_id}_alerts":
                    return _Target(entry.entry_id, data, entry.options, KIND_ALERTS, env_id)
        elif reg.translation_key == "approvals" and reg.unique_id == f"{iid}_approvals":
            return _Target(entry.entry_id, data, entry.options, KIND_APPROVALS)
        raise _refuse("target_wrong_kind")

    device = dr.async_get(hass).async_get(reg.device_id) if reg.device_id else None
    if device is not None:
        for domain, identifier in device.identifiers:
            if domain != DOMAIN:
                continue
            if device.model == "Stack" and identifier.startswith(f"{iid}_stack_"):
                name = identifier[len(f"{iid}_stack_") :]
                for env_id, coordinator in data.environments.items():
                    if coordinator.data is not None and name in coordinator.data.stacks:
                        return _Target(
                            entry.entry_id, data, entry.options, KIND_STACK, env_id, name
                        )
            if device.model == "Container":
                # The longest environment id that fits, so one id may start with another.
                for env_id in sorted(data.environments, key=len, reverse=True):
                    prefix = f"{iid}_{env_id}_container_"
                    if identifier.startswith(prefix):
                        return _Target(
                            entry.entry_id,
                            data,
                            entry.options,
                            KIND_CONTAINER,
                            env_id,
                            identifier[len(prefix) :],
                        )
    raise _refuse("target_wrong_kind")


async def _check_caller(
    hass: HomeAssistant, verb: str, context: Context, target: _Target
) -> str | None:
    """The calling user's name; raises Unauthorized if `verb` needs an admin they are not.

    A call without a user (an automation or a script) is allowed, as for any HA action.
    """
    user = await hass.auth.async_get_user(context.user_id) if context.user_id else None
    if verb in _ADMIN_VERBS and context.user_id is not None:
        if user is None or not user.is_admin or not user.is_active:
            raise Unauthorized(
                context=context, user_id=context.user_id, config_entry_id=target.entry_id
            )
    return user.name if user is not None else None


def _require(allowed: bool, feature: str) -> None:
    if not allowed:
        raise _refuse("feature_unavailable", feature=feature)


def _check_feature(verb: str, target: _Target) -> None:
    perms = target.data.permissions
    options = target.options
    if verb == VERB_CONTAINER:
        scoped = scoped_permissions(perms, target.env_id or "")
        _require(can_act(feature_state("container_control", scoped, options)), "container_control")
    elif verb == VERB_STACK:
        scoped = scoped_permissions(perms, target.env_id or "")
        _require(can_act(feature_state("stack_control", scoped, options)), "stack_control")
    elif verb == VERB_ACK:
        scoped = scoped_permissions(perms, target.env_id or "")
        _require(can_act(feature_state("alert_ack", scoped, options)), "alert_ack")
    elif verb == VERB_APPROVE:
        _require(can_act(feature_state("approve", perms, options)), "approve")
    else:
        on = feature_state("approvals", perms, options).on and perms.has("approvals.decide")
        _require(on, "approvals")


def user_phone_targets(hass: HomeAssistant, user_id: str | None) -> list[str]:
    """The notify targets (`notify.mobile_app_<device>`) of the phones this HA user has."""
    if not user_id:
        return []
    targets: list[str] = []
    for entry in hass.config_entries.async_entries("mobile_app"):
        device_name = entry.data.get("device_name")
        if entry.data.get("user_id") == user_id and isinstance(device_name, str) and device_name:
            targets.append(f"notify.mobile_app_{slugify(device_name)}")
    return targets


def identity_mode(options: Mapping[str, Any]) -> str:
    mode = options.get(CONF_APPROVAL_IDENTITY, IDENTITY_BASIC)
    return mode if mode in IDENTITY_MODES else IDENTITY_BASIC


def mapped_user(
    hass: HomeAssistant, options: Mapping[str, Any], user_id: str | None, device: str | None
) -> str:
    """The McHarbor user of the HA user, through the phones the user has and the map.

    With `device` (the phone that sent a notification action), only that phone counts, and
    it must be the user's own. Refuses when there is none, or the phones say two people.
    """
    phone_map = options.get(CONF_PHONE_MAP)
    if not isinstance(phone_map, Mapping):
        phone_map = {}
    phones = user_phone_targets(hass, user_id)
    if device is not None:
        phones = [phone for phone in phones if phone == device]
    names: dict[str, str] = {}
    for phone in phones:
        value = phone_map.get(phone)
        if isinstance(value, str) and value.strip():
            names.setdefault(value.strip().lower(), value.strip())
    if not names:
        raise _refuse("identity_unmapped")
    if len(names) > 1:
        raise _refuse("identity_ambiguous")
    return next(iter(names.values()))


def _decide_note(
    mode: str, ha_name: str, mapped: str | None, device: str | None, extra: str | None
) -> str:
    who = ha_name if device is None else f"{ha_name} via {device}"
    text = f"{NOTE_PREFIX}{mapped} ({who})" if mode == IDENTITY_PHONE_MAP else f"{NOTE_PREFIX}{who}"
    if extra:
        text = f"{text} - {extra}"
    return text[:MAX_NOTE_LEN]


async def _decide(
    hass: HomeAssistant,
    verb: str,
    target: _Target,
    data: Mapping[str, Any],
    user_id: str | None,
    ha_name: str | None,
    device: str | None,
    audit: _Audit,
) -> str:
    approve = verb == VERB_APPROVE
    feed = target.data.approvals_feed
    approval = feed.pending.get(data["approval"]) if feed is not None else None
    if approval is None:
        raise _refuse("approval_unknown")
    audit.object = approval.resource_name

    mode = identity_mode(target.options)
    mapped: str | None = None
    on_behalf_of: str | None = None
    if mode != IDENTITY_BASIC:
        if mode == IDENTITY_ON_BEHALF and not supports_on_behalf(target.data.permissions):
            raise _refuse("on_behalf_unsupported")
        mapped = mapped_user(hass, target.options, user_id, device)
        if approve and mapped.lower() == approval.requester_name.strip().lower():
            raise _refuse("separation_of_duties")
        if mode == IDENTITY_ON_BEHALF:
            on_behalf_of = mapped
    name = clean_text(ha_name, MAX_NAME_LEN) or AUTOMATION
    note = _decide_note(mode, name, mapped, device, clean_text(data.get("note"), MAX_NOTE_LEN))

    try:
        await target.data.client.decide_approval(
            approval.id, approve, note, on_behalf_of=on_behalf_of
        )
    except McHarborPermissionError as err:
        _LOGGER.warning("%s was refused by McHarbor (%s)", verb, type(err).__name__)
        if err.reason in _REFUSAL_REASONS:
            raise _refuse(err.reason) from None
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="permission_denied",
            translation_placeholders={"permission": "approvals.decide"},
        ) from None
    except McHarborApiError as err:
        _LOGGER.warning("%s failed (%s)", verb, type(err).__name__)
        if err.reason in _CLOSED_REASONS:
            raise _refuse("approval_closed") from None
        raise action_failed() from None
    except McHarborError as err:
        _LOGGER.warning("%s failed (%s)", verb, type(err).__name__)
        raise action_failed() from None
    if feed is not None:
        await feed.async_request_refresh()
    return ACTION_RESULT_DONE


async def _acknowledge(
    target: _Target, data: Mapping[str, Any], entity_id: str, audit: _Audit
) -> str:
    alerts = target.data.alerts
    event = alerts.data.get(data["alert"]) if alerts is not None and alerts.data else None
    if event is None or event.environment_id != target.env_id:
        raise _refuse("alert_unknown")
    audit.object = event.alert_name
    if not (event.alert_id and event.environment_id and event.subject_id):
        raise _refuse("alert_not_acknowledgeable")
    coordinator = target.data.environments[event.environment_id]
    rule_id, env_id, subject_id = event.alert_id, event.environment_id, event.subject_id
    done = await run_action(
        coordinator.hass,
        target.data,
        coordinator,
        label=f"acknowledge alert {event.alert_name}",
        entity_id=entity_id,
        call=lambda: target.data.client.acknowledge_alert(rule_id, env_id, subject_id),
        permission="alerts.acknowledge",
    )
    if not done:
        return ACTION_RESULT_HELD
    if alerts is not None:
        await alerts.async_request_refresh()
    return ACTION_RESULT_DONE


async def _control(
    verb: str, target: _Target, data: Mapping[str, Any], entity_id: str, audit: _Audit
) -> str:
    coordinator = target.data.environments[target.env_id or ""]
    snapshot = coordinator.data
    name = target.name or ""
    audit.object = name
    action = data["action"]
    client = target.data.client
    env_id = coordinator.env_id
    if verb == VERB_CONTAINER:
        container = snapshot.containers.get(name) if snapshot is not None else None
        if container is None or container.protected:
            raise action_failed()
        container_id = container.id  # read now: a recreated container has a new id
        done = await run_action(
            coordinator.hass,
            target.data,
            coordinator,
            label=f"{action} container {name}",
            entity_id=entity_id,
            call=lambda: client.container_action(env_id, container_id, action),
            permission=PERM_CONTAINERS,
            refresh_stacks=container.stack_name is not None,
        )
    else:
        stack = snapshot.stacks.get(name) if snapshot is not None else None
        if stack is None or stack.protected:
            raise action_failed()
        done = await run_action(
            coordinator.hass,
            target.data,
            coordinator,
            label=f"{action} stack {name}",
            entity_id=entity_id,
            call=lambda: client.stack_action(env_id, name, action),
            permission=PERM_STACKS,
        )
    return ACTION_RESULT_DONE if done else ACTION_RESULT_HELD


async def _dispatch(
    hass: HomeAssistant,
    verb: str,
    entity_id: str,
    data: Mapping[str, Any],
    context: Context,
    device: str | None,
    audit: _Audit,
    names: dict[str, str | None],
) -> str:
    target = _resolve(hass, entity_id)
    audit.entry_id = target.entry_id
    if target.kind != _KIND_OF_VERB[verb]:
        raise _refuse("target_wrong_kind")
    names["user"] = await _check_caller(hass, verb, context, target)
    _check_feature(verb, target)
    if verb in (VERB_CONTAINER, VERB_STACK):
        return await _control(verb, target, data, entity_id, audit)
    if verb == VERB_ACK:
        return await _acknowledge(target, data, entity_id, audit)
    return await _decide(hass, verb, target, data, context.user_id, names["user"], device, audit)


async def async_run_verb(
    hass: HomeAssistant,
    verb: str,
    target_entity_id: str,
    data: Mapping[str, Any],
    *,
    context: Context,
    source: str,
    device: str | None = None,
) -> str:
    """Run one action; returns "done" or "held", or raises a translated error.

    Used by the services and by the phone buttons. `data` and the entity id are checked
    again here, so no caller can skip the schema. Fires one `mcharbor_action` event.
    """
    audit = _Audit()
    names: dict[str, str | None] = {"user": None}
    result = ACTION_RESULT_FAILED
    try:
        schema = _DATA_SCHEMAS.get(verb)
        try:
            if schema is None:
                raise vol.Invalid("unknown action")
            entity_id = cv.entity_id(target_entity_id)
            clean = schema(dict(data))
        except vol.Invalid:
            raise _refuse("invalid_data") from None
        try:
            result = await _dispatch(hass, verb, entity_id, clean, context, device, audit, names)
        except Unauthorized:
            result = ACTION_RESULT_DENIED
            raise
        except HomeAssistantError as err:
            key = getattr(err, "translation_key", None)
            result = ACTION_RESULT_DENIED if key in _DENIED_KEYS else ACTION_RESULT_FAILED
            raise
        return result
    finally:
        if names["user"] is None and context.user_id is not None:
            user = await hass.auth.async_get_user(context.user_id)
            names["user"] = user.name if user is not None else None
        fire_action_event(
            hass,
            action=verb,
            source=source,
            entry_id=audit.entry_id,
            target=target_entity_id,
            object=audit.object,
            result=result,
            user_id=context.user_id,
            user_name=names["user"],
            device=device,
        )


def _handler(hass: HomeAssistant, verb: str) -> Callable[[ServiceCall], Any]:
    async def handle(call: ServiceCall) -> None:
        data = dict(call.data)
        entity_id = data.pop("entity_id")[0]
        await async_run_verb(
            hass, verb, entity_id, data, context=call.context, source=ACTION_SOURCE_SERVICE
        )

    return handle


def async_register_services(hass: HomeAssistant) -> None:
    """Register the five actions (once, for all entries)."""
    for verb in VERBS:
        hass.services.async_register(DOMAIN, verb, _handler(hass, verb), schema=_CALL_SCHEMAS[verb])
