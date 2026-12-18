"""Event entities: alerts per environment, approvals per instance."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import McHarborConfigEntry
from .alerts import STATE_FIRING, STATE_RESOLVED, AlertsCoordinator
from .api.models import AlertEvent, Approval
from .approvals_feed import EVENT_TYPES as APPROVAL_EVENT_TYPES
from .approvals_feed import ApprovalsCoordinator
from .entity import apply_assist, environment_device, instance_device
from .features import entity_features, scoped_permissions

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    if data.approvals_feed is not None and "approvals" in entity_features(
        data.permissions, entry.options
    ):
        # Approvals are global, so one entity on the instance device.
        async_add_entities([ApprovalsEvent(data.approvals_feed, instance_device(data))])
    if data.alerts is None:
        return
    for env_id in data.environments:
        enabled = entity_features(scoped_permissions(data.permissions, env_id), entry.options)
        if "alerts" not in enabled:
            continue
        device = environment_device(data, data.environment_info[env_id])
        async_add_entities(
            [AlertsEvent(data.alerts, device, env_id, can_ack="alert_ack" in enabled)]
        )


class AlertsEvent(EventEntity):
    """Fires `firing` and `resolved` for the alerts of one environment.

    The bus event `mcharbor_alert` stays as it was; this entity is added next to it.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "alerts"
    _attr_should_poll = False
    _attr_event_types = [STATE_FIRING, STATE_RESOLVED]

    def __init__(
        self, coordinator: AlertsCoordinator, device: DeviceInfo, env_id: str, *, can_ack: bool
    ) -> None:
        apply_assist(self, coordinator.config_entry.options)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_alerts"
        self._coordinator = coordinator
        self._env_id = env_id
        self._can_ack = can_ack

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._coordinator.async_add_transition_listener(self._on_transition)
        )

    @callback
    def _on_transition(self, alert: AlertEvent, state: str) -> None:
        if alert.environment_id != self._env_id:
            return
        # Only a firing alert with something to act on can be acknowledged.
        can_ack = (
            state == STATE_FIRING
            and self._can_ack
            and bool(alert.subject_id)
            and bool(alert.environment_id)
        )
        self._trigger_event(
            state,
            {
                "alert": alert.id,
                "alert_name": alert.alert_name,
                "severity": alert.severity,
                "subject": alert.subject_name,
                "message": alert.message,
                "can_acknowledge": can_ack,
            },
        )
        self.async_write_ha_state()


class ApprovalsEvent(EventEntity):
    """Fires when an approval request is made and when it is decided, expires or runs.

    One per instance: McHarbor approvals are global. The bus event `mcharbor_approval`
    (HA's own held actions) stays as it was; this entity is added next to it. There is no
    Approve or Deny here; those are actions, never entities.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "approvals"
    _attr_should_poll = False
    _attr_event_types = APPROVAL_EVENT_TYPES

    def __init__(self, coordinator: ApprovalsCoordinator, device: DeviceInfo) -> None:
        apply_assist(self, coordinator.config_entry.options)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_approvals"
        self._coordinator = coordinator

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._coordinator.async_add_transition_listener(self._on_transition)
        )

    @callback
    def _on_transition(self, approval: Approval, event_type: str) -> None:
        self._trigger_event(
            event_type,
            {
                "approval": approval.id,
                "category": approval.category,
                "resource": approval.resource_name,
                "requester": approval.requester_name,
                "environment": self._coordinator.environment_name(approval),
                "expires_at": approval.expires_at.isoformat() if approval.expires_at else None,
            },
        )
        self.async_write_ha_state()
