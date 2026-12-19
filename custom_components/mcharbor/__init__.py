"""The McHarbor integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .alerts import AlertsCoordinator
from .api.client import McHarborClient
from .api.models import Environment, Permissions
from .approvals import ApprovalTracker, async_remove_approval_store
from .approvals_feed import ApprovalsCoordinator, async_remove_feed_store
from .backups import BackupsCoordinator
from .cleanup import (
    GoneDeviceRemover,
    async_remove_gone_store,
    gone,
    remove_disabled_feature_entities,
    remove_transient_devices,
    remove_unfollowed_devices,
)
from .config_flow import (
    CannotConnect,
    InvalidAuth,
    KeyTooBroad,
    MissingPermissions,
    UnsupportedVersion,
    ValidationResult,
    validate_connection,
)
from .const import (
    CONF_API_KEY,
    CONF_ENVIRONMENTS,
    CONF_REMOVE_GONE_HOURS,
    CONF_UPDATE_INTERVAL_HOURS,
    CONF_URL,
    CONF_VERIFY_SSL,
    DEFAULT_REMOVE_GONE_HOURS,
    DEFAULT_UPDATE_INTERVAL_HOURS,
    DOMAIN,
    MAX_REMOVE_GONE_HOURS,
    MIN_UPDATE_INTERVAL_HOURS,
    PERM_HOST_VIEW,
    USER_AGENT,
)
from .coordinator import EnvironmentCoordinator, HostCoordinator, UpdateCoordinator
from .entity import environment_device, instance_device
from .features import FeatureState, feature_state, scoped_permissions, unused_permissions
from .insights import HealthCoordinator
from .live import EventListener
from .maintenance import MaintenanceCoordinator
from .notify_actions import NotifyActions, async_setup_listener
from .origin import async_track_origins
from .policy import ALLOWED_PERMISSIONS, Verdict
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.EVENT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

ISSUE_KEY_TOO_BROAD = "key_too_broad"
ISSUE_KEY_TOO_BROAD_COMMERCIAL = "key_too_broad_commercial"
ISSUE_KEY_PERMISSION_UNUSED = "permission_unused"
_MAX_PLACEHOLDER_LEN = 200


@dataclass
class McHarborData:
    """Runtime data of one config entry."""

    client: McHarborClient
    instance_id: str
    version: str
    permissions: Permissions
    environments: dict[str, EnvironmentCoordinator]
    # Environment objects as listed at setup; used for device names even when a
    # coordinator has no data yet.
    environment_info: dict[str, Environment] = field(default_factory=dict)
    listeners: list[EventListener] = field(default_factory=list)
    updates: dict[str, UpdateCoordinator] = field(default_factory=dict)
    # Only for environments where the key may read the host (host.view).
    hosts: dict[str, HostCoordinator] = field(default_factory=dict)
    alerts: AlertsCoordinator | None = None
    # Every pending approval of the instance, for the event entity; only while the
    # `approvals` feature is on. (`approvals` below follows HA's own held actions.)
    approvals_feed: ApprovalsCoordinator | None = None
    # Created only for environments where the feature is on for this key.
    health: dict[str, HealthCoordinator] = field(default_factory=dict)
    backups: dict[str, BackupsCoordinator] = field(default_factory=dict)
    maintenance: MaintenanceCoordinator | None = None
    # Phone notifications with buttons; None unless a notify feature is on.
    notify: NotifyActions | None = None
    tier: str | None = None
    verdict: Verdict = Verdict.OK
    # Built in async_setup_entry once this object exists (the tracker needs it).
    approvals: ApprovalTracker = field(init=False)


type McHarborConfigEntry = ConfigEntry[McHarborData]


def _issue_id(entry: ConfigEntry, key: str) -> str:
    return f"{key}_{entry.entry_id}"


def _extra_permissions(perms: Permissions) -> str:
    """Names of permissions outside the allowlist (never the key itself)."""
    extra = set(perms.permissions) - ALLOWED_PERMISSIONS
    for env_perms in perms.environments.values():
        extra |= set(env_perms) - ALLOWED_PERMISSIONS
    names = sorted(extra)
    if perms.wildcard:
        names.insert(0, "*")
    text = ", ".join(names) or "-"
    if len(text) > _MAX_PLACEHOLDER_LEN:
        text = text[: _MAX_PLACEHOLDER_LEN - 1] + "…"
    return text


_LEGACY_REMOVE_GONE_DAYS = "remove_gone_days"


def _remove_gone_hours(entry: ConfigEntry) -> int:
    value = entry.options.get(CONF_REMOVE_GONE_HOURS, DEFAULT_REMOVE_GONE_HOURS)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_REMOVE_GONE_HOURS
    return min(MAX_REMOVE_GONE_HOURS, max(0, int(value)))


def _update_interval_hours(entry: ConfigEntry) -> int:
    value = entry.options.get(CONF_UPDATE_INTERVAL_HOURS, DEFAULT_UPDATE_INTERVAL_HOURS)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_UPDATE_INTERVAL_HOURS
    return max(MIN_UPDATE_INTERVAL_HOURS, int(value))


def _delete_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    # permission_unused is excluded: deleting it here would drop an Ignore on every setup.
    for key in (ISSUE_KEY_TOO_BROAD, ISSUE_KEY_TOO_BROAD_COMMERCIAL):
        ir.async_delete_issue(hass, DOMAIN, _issue_id(entry, key))


def _apply_unused_permissions(
    hass: HomeAssistant, entry: ConfigEntry, perms: Permissions
) -> None:
    """Warn about held permissions no enabled feature uses; the integration keeps running."""
    unused = unused_permissions(perms, entry.options)
    issue_id = _issue_id(entry, ISSUE_KEY_PERMISSION_UNUSED)
    if not unused:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    text = ", ".join(f"{perm} ({feature})" for perm, feature in unused.items())
    if len(text) > _MAX_PLACEHOLDER_LEN:
        text = text[: _MAX_PLACEHOLDER_LEN - 1] + "…"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_KEY_PERMISSION_UNUSED,
        translation_placeholders={"unused": text},
    )


def _apply_verdict(hass: HomeAssistant, entry: ConfigEntry, result: ValidationResult) -> None:
    if result.verdict is Verdict.WARN:
        ir.async_delete_issue(hass, DOMAIN, _issue_id(entry, ISSUE_KEY_TOO_BROAD_COMMERCIAL))
        ir.async_create_issue(
            hass,
            DOMAIN,
            _issue_id(entry, ISSUE_KEY_TOO_BROAD),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_KEY_TOO_BROAD,
            translation_placeholders={"extra": _extra_permissions(result.permissions)},
        )
    else:
        _delete_issues(hass, entry)


def _refuse_commercial(hass: HomeAssistant, entry: ConfigEntry) -> None:
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry, ISSUE_KEY_TOO_BROAD))
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(entry, ISSUE_KEY_TOO_BROAD_COMMERCIAL),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_KEY_TOO_BROAD_COMMERCIAL,
    )


def _create_feature_coordinators(
    hass: HomeAssistant, entry: ConfigEntry, data: McHarborData, perms: Permissions
) -> None:
    """Health, backups and maintenance: a coordinator only where the feature is ON.

    Judged per environment with the permissions that hold there, as the platforms do.
    """
    maintained: list[str] = []
    for env_id in data.environments:
        scoped = scoped_permissions(perms, env_id)
        if feature_state("health", scoped, entry.options).on:
            data.health[env_id] = HealthCoordinator(hass, data.client, env_id, entry)
        if feature_state("backups", scoped, entry.options).on:
            data.backups[env_id] = BackupsCoordinator(hass, data.client, env_id, entry)
        if feature_state("maintenance", scoped, entry.options).on:
            maintained.append(env_id)
    if maintained:
        data.maintenance = MaintenanceCoordinator(hass, data.client, maintained, entry)


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions once; they work on whichever entry the target entity belongs to."""
    async_register_services(hass)
    async_setup_listener(hass)
    # Remember who started automations and scripts, for the admin-only actions. Kept for
    # the life of Home Assistant, so a chain that starts before an entry loads, while its
    # setup retries or across an options reload is still known.
    async_track_origins(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: McHarborConfigEntry) -> bool:
    """Set up McHarbor from a config entry."""
    url = entry.data[CONF_URL]
    api_key = entry.data[CONF_API_KEY]
    verify_ssl = entry.data[CONF_VERIFY_SSL]

    try:
        result = await validate_connection(hass, url, api_key, verify_ssl)
    except InvalidAuth as err:
        raise ConfigEntryAuthFailed("API key rejected") from err
    except CannotConnect as err:
        raise ConfigEntryNotReady("Cannot connect to McHarbor") from err
    except UnsupportedVersion as err:
        raise ConfigEntryError("McHarbor version is not supported") from err
    except MissingPermissions as err:
        raise ConfigEntryError("API key lacks required permissions") from err
    except KeyTooBroad as err:
        _refuse_commercial(hass, entry)
        raise ConfigEntryError("API key is too broad for this install") from err
    if result.verdict is Verdict.REFUSE:
        _refuse_commercial(hass, entry)
        raise ConfigEntryError("API key is too broad for this install")
    _apply_verdict(hass, entry, result)
    _apply_unused_permissions(hass, entry, result.permissions)
    session = async_get_clientsession(hass, verify_ssl=verify_ssl)
    client = McHarborClient(session, url, api_key, verify_ssl=verify_ssl, user_agent=USER_AGENT)

    listed = {e.id: e for e in result.environments}
    coordinators: dict[str, EnvironmentCoordinator] = {}
    for env_id in entry.options.get(CONF_ENVIRONMENTS, []):
        environment = listed.get(env_id)
        if environment is None:
            _LOGGER.warning("Environment %s is no longer available and is skipped", env_id)
            continue
        coordinators[env_id] = EnvironmentCoordinator(hass, entry, client, environment)

    interval_hours = _update_interval_hours(entry)
    data = McHarborData(
        client=client,
        instance_id=result.instance_id,
        version=result.version,
        permissions=result.permissions,
        tier=result.tier,
        verdict=result.verdict,
        environments=coordinators,
        environment_info={env_id: listed[env_id] for env_id in coordinators},
        # Checks start when update entities register (in the background), not here.
        updates={
            env_id: UpdateCoordinator(hass, entry, client, coordinator, interval_hours)
            for env_id, coordinator in coordinators.items()
        },
        hosts={
            env_id: HostCoordinator(hass, entry, client, env_id)
            for env_id in coordinators
            if result.permissions.has(PERM_HOST_VIEW, env_id)
            and feature_state(
                "host", scoped_permissions(result.permissions, env_id), entry.options
            ).on
        },
    )
    # Only while the alerts feature is on: no polling, events or notifications otherwise.
    # (One coordinator per instance: alerts.view must be held globally, as before.)
    if (
        result.permissions.has("alerts.view")
        and feature_state("alerts", result.permissions, entry.options).on
    ):
        data.alerts = AlertsCoordinator(
            hass, entry, client, {e: i.name or e for e, i in data.environment_info.items()}
        )
    # One per instance, judged with the key's permissions as a whole; none while the
    # feature is off or the key cannot read approvals.
    if feature_state("approvals", result.permissions, entry.options).on:
        data.approvals_feed = ApprovalsCoordinator(
            hass, client, entry, {e: i.name or e for e, i in data.environment_info.items()}
        )
    elif feature_state("approvals", result.permissions, entry.options).state is (
        FeatureState.OFF_BY_USER
    ):
        # Turned off by the user: forget the open requests, so that turning it on again
        # starts fresh. A reload with the feature on keeps them.
        await async_remove_feed_store(hass, entry)
    _create_feature_coordinators(hass, entry, data, result.permissions)
    data.approvals = ApprovalTracker(hass, entry, client, data)
    entry.runtime_data = data

    try:
        if data.approvals_feed is not None:
            await data.approvals_feed.async_load()  # before the first poll
        if data.alerts is not None:
            # Polling only runs while something listens; events and notifications must
            # not depend on the optional sensor being enabled. Dropped on shutdown.
            entry.async_on_unload(data.alerts.async_add_listener(lambda: None))
        if data.approvals_feed is not None:
            # Same for approvals: the event entity does not listen as a coordinator entity.
            entry.async_on_unload(data.approvals_feed.async_add_listener(lambda: None))
        for env_id, coordinator in coordinators.items():
            try:
                await coordinator.async_config_entry_first_refresh()
            except ConfigEntryNotReady as err:
                # Only this environment is unavailable; its coordinator keeps retrying.
                _LOGGER.warning(
                    "Environment %s is not ready (%s), will retry", env_id, type(err).__name__
                )

        if data.alerts is not None:
            # Never fails setup: a failed refresh leaves the alerts unavailable and retries.
            await data.alerts.async_refresh()

        # Devices the entities hang off must exist before the platforms add children.
        device_registry = dr.async_get(hass)
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, **instance_device(data)
        )
        for environment in data.environment_info.values():
            device_registry.async_get_or_create(
                config_entry_id=entry.entry_id, **environment_device(data, environment)
            )
        remove_transient_devices(device_registry, entry, data)
        remove_unfollowed_devices(device_registry, entry, data)
        remove_disabled_feature_entities(er.async_get(hass), device_registry, entry, data)
        if hours := _remove_gone_hours(entry):
            remover = GoneDeviceRemover(hass, entry, data, timedelta(hours=hours))
            await remover.async_load()
            remover.start()
        else:
            await async_remove_gone_store(hass, entry.entry_id)

        for coordinator in coordinators.values():
            listener = EventListener(hass, client, coordinator)
            data.listeners.append(listener)
            listener.start()

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        notify = NotifyActions(hass, entry, data)
        if notify.wanted:
            # Only when a notify feature is on: otherwise nothing listens or sends.
            data.notify = notify
            notify.start()
            entry.async_on_unload(notify.stop)
        for env_id, host in data.hosts.items():
            # First reading in the background; polling continues while a sensor listens.
            entry.async_create_background_task(
                hass, host.async_refresh(), f"{DOMAIN}_{env_id}_host_first_refresh"
            )
        # First readings in the background; they poll on while an entity listens.
        for env_id, health in data.health.items():
            entry.async_create_background_task(
                hass, health.async_refresh(), f"{DOMAIN}_{env_id}_health_first_refresh"
            )
        for env_id, backups in data.backups.items():
            entry.async_create_background_task(
                hass, backups.async_refresh(), f"{DOMAIN}_{env_id}_backups_first_refresh"
            )
        if data.maintenance is not None:
            entry.async_create_background_task(
                hass, data.maintenance.async_refresh(), f"{DOMAIN}_maintenance_first_refresh"
            )
        if data.approvals_feed is not None:
            entry.async_create_background_task(
                hass, data.approvals_feed.async_refresh(), f"{DOMAIN}_approvals_first_refresh"
            )
        # In the background: a slow McHarbor must not hold up setup.
        entry.async_create_background_task(
            hass, data.approvals.resume(), f"{DOMAIN}_resume_approvals"
        )
    except BaseException:
        # Setup failed (including reauth): nothing may keep running.
        await _async_cleanup(data)
        raise
    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: McHarborConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting a container or stack device whose object no longer exists."""
    return gone(entry.runtime_data, device) is True


async def _async_cleanup(data: McHarborData) -> None:
    """Stop listeners, then shut down coordinators; one failure never skips the rest."""
    for listener in data.listeners:
        try:
            await listener.stop()
        except Exception as err:  # noqa: BLE001 - keep cleaning up
            _LOGGER.warning("Stopping an event listener failed (%s)", type(err).__name__)
    try:
        await data.approvals.stop()
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Stopping approval tracking failed (%s)", type(err).__name__)
    coordinators = [*data.updates.values(), *data.hosts.values(), *data.environments.values()]
    if data.alerts is not None:
        coordinators.append(data.alerts)
    if data.approvals_feed is not None:
        coordinators.append(data.approvals_feed)
    coordinators += [*data.health.values(), *data.backups.values()]
    if data.maintenance is not None:
        coordinators.append(data.maintenance)
    for coordinator in coordinators:
        try:
            await coordinator.async_shutdown()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Shutting down a coordinator failed (%s)", type(err).__name__)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """1.1 -> 1.2: the device-removal delay moved from days to hours."""
    if entry.version == 1 and entry.minor_version < 2:
        options = dict(entry.options)
        days = options.pop(_LEGACY_REMOVE_GONE_DAYS, None)
        if (
            CONF_REMOVE_GONE_HOURS not in options
            and isinstance(days, (int, float))
            and not isinstance(days, bool)
        ):
            options[CONF_REMOVE_GONE_HOURS] = min(MAX_REMOVE_GONE_HOURS, max(0, int(days)) * 24)
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: McHarborConfigEntry) -> bool:
    """Unload platforms first; only then stop listeners and coordinators."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await _async_cleanup(entry.runtime_data)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: McHarborConfigEntry) -> None:
    """Drop the repair issues and the stores of a removed entry."""
    _delete_issues(hass, entry)
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry, ISSUE_KEY_PERMISSION_UNUSED))
    await async_remove_approval_store(hass, entry)
    await async_remove_feed_store(hass, entry)
    await async_remove_gone_store(hass, entry.entry_id)
