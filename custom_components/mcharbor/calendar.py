"""Calendar: the maintenance of one environment."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import McHarborConfigEntry
from .entity import apply_assist, environment_device
from .features import entity_features, scoped_permissions
from .maintenance import MaintenanceCoordinator

PARALLEL_UPDATES = 0

# A period with no end is shown until this long after now (or after its start, if later).
OPEN_ENDED = timedelta(hours=1)
DEFAULT_SUMMARY = "Maintenance"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: McHarborConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    maintenance = data.maintenance
    if maintenance is None:
        return
    for env_id in data.environments:
        enabled = entity_features(scoped_permissions(data.permissions, env_id), entry.options)
        if "maintenance" in enabled and env_id in maintenance.env_ids:
            device = environment_device(data, data.environment_info[env_id])
            async_add_entities([MaintenanceCalendar(maintenance, device, env_id)])


class MaintenanceCalendar(CoordinatorEntity[MaintenanceCoordinator], CalendarEntity):
    """The maintenance period in progress and the next run of each enabled window.

    McHarbor gives only the next run of a window, so a window shows once, not as a series.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "maintenance_calendar"

    def __init__(
        self, coordinator: MaintenanceCoordinator, device: DeviceInfo, env_id: str
    ) -> None:
        super().__init__(coordinator)
        apply_assist(self, coordinator.config_entry.options)
        identifier = next(iter(device["identifiers"]))[1]
        self._attr_device_info = device
        self._attr_unique_id = f"{identifier}_maintenance_calendar"
        self._env_id = env_id
        # When an open-ended period without a start time was first seen.
        self._seen_open: datetime | None = None

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.data is not None
            and not self.coordinator.stopped_for(self._env_id)
        )

    def _events(self) -> list[CalendarEvent]:
        data = self.coordinator.data
        if data is None:
            return []
        now = dt_util.utcnow()
        events: list[CalendarEvent] = []
        if (state := data.states.get(self._env_id)) is not None:
            if state.until is not None:
                self._seen_open = None
                start, end = state.started_at or now, state.until
            else:
                # The start must not move between reads, or an "event start"
                # automation fires on every refresh and "event end" never fires.
                if state.started_at is not None:
                    start = state.started_at
                else:
                    if self._seen_open is None:
                        self._seen_open = now
                    start = self._seen_open
                end = max(start, now) + OPEN_ENDED
            if end > start:
                events.append(
                    CalendarEvent(
                        start=start,
                        end=end,
                        summary=state.reason or DEFAULT_SUMMARY,
                        uid=f"{self._env_id}:period",
                    )
                )
        else:
            self._seen_open = None
        for window in data.windows.get(self._env_id, []):
            if not window.enabled or window.next_run_at is None:
                continue
            events.append(
                CalendarEvent(
                    start=window.next_run_at,
                    end=window.next_run_at + timedelta(minutes=max(window.duration_minutes, 1)),
                    summary=window.name or DEFAULT_SUMMARY,
                    description=window.reason or None,
                    uid=f"{window.id}:{window.next_run_at.isoformat()}",
                )
            )
        return sorted(events, key=lambda e: e.start)

    @property
    def event(self) -> CalendarEvent | None:
        """The period in progress, else the one that starts next."""
        now = dt_util.utcnow()
        return next((e for e in self._events() if e.end > now), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [e for e in self._events() if e.start < end_date and e.end > start_date]
