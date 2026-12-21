"""Config, options, reauth and reconfigure flows for McHarbor."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.translation import async_get_translations

from .api.client import McHarborClient, normalize_url
from .api.errors import (
    McHarborApiError,
    McHarborAuthError,
    McHarborCertificateError,
    McHarborConnectionError,
    McHarborError,
    McHarborPermissionError,
)
from .api.models import Environment, Permissions
from .const import (
    ASSIST_FOLLOW,
    ASSIST_MODES,
    CONF_ALERT_NOTIFICATIONS,
    CONF_API_KEY,
    CONF_APPROVAL_IDENTITY,
    CONF_APPROVER_TARGETS,
    CONF_ASSIST,
    CONF_CONTAINERS,
    CONF_ENVIRONMENTS,
    CONF_FEATURES,
    CONF_LABELS,
    CONF_NOTIFY_TARGETS,
    CONF_PHONE_MAP,
    CONF_REMOVE_GONE_HOURS,
    CONF_STACKS,
    CONF_UNLOCK_APPROVE,
    CONF_UNLOCK_INSTALL,
    CONF_UPDATE_INTERVAL_HOURS,
    CONF_URL,
    CONF_VERIFY_SSL,
    DEFAULT_ALERT_NOTIFICATIONS,
    DEFAULT_REMOVE_GONE_HOURS,
    DEFAULT_UPDATE_INTERVAL_HOURS,
    DOMAIN,
    IDENTITY_BASIC,
    IDENTITY_MODES,
    IDENTITY_ON_BEHALF,
    MAX_REMOVE_GONE_HOURS,
    MIN_MCHARBOR_VERSION,
    MIN_UPDATE_INTERVAL_HOURS,
    REQUIRED_PERMISSIONS,
    USER_AGENT,
)
from .features import (
    FEATURES,
    Feature,
    FeatureResult,
    FeatureState,
    entity_features,
    feature_state,
    scoped_permissions,
    switched_on,
)
from .features import supports_on_behalf as features_supports_on_behalf
from .filters import Selection, estimate, parse_label
from .phones import async_phones, phone_ids_by_target
from .policy import (
    ALLOWED_PERMISSIONS,
    Verdict,
    key_scope_verdict,
    missing_required,
    version_supported,
)

_LOGGER = logging.getLogger(__name__)

MAX_PLACEHOLDER_LEN = 200

# Masks the API key in the form.
_API_KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _cap(text: str) -> str:
    """Bound server-supplied text before it goes into a form placeholder."""
    return text if len(text) <= MAX_PLACEHOLDER_LEN else text[: MAX_PLACEHOLDER_LEN - 1] + "…"


MIN_VERSION_TEXT = ".".join(str(p) for p in MIN_MCHARBOR_VERSION)


class CannotConnect(Exception):
    """The server could not be reached or answered badly."""


class CertificateInvalid(CannotConnect):
    """The server's certificate could not be verified."""


class InvalidAuth(Exception):
    """The API key was rejected."""


class UnsupportedVersion(Exception):
    """The server is older than the minimum supported version."""

    def __init__(self, version: str) -> None:
        super().__init__("unsupported McHarbor version")
        self.version = version


class MissingPermissions(Exception):
    """The key lacks permissions the integration needs."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__("missing permissions")
        self.missing = missing


class KeyTooBroad(Exception):
    """The key is over-broad and the install type does not allow that."""


@dataclass(frozen=True)
class ValidationResult:
    instance_id: str
    version: str
    permissions: Permissions
    tier: str | None
    verdict: Verdict
    environments: list[Environment]


async def validate_connection(
    hass: HomeAssistant, url: str, api_key: str, verify_ssl: bool
) -> ValidationResult:
    """Check the server, version, key permissions and key scope.

    Order matters: older McHarbor builds may not expose permission fields, so
    the version is checked before permissions. Raises one of the flow errors
    above. Error text never contains the API key.
    """
    session = async_get_clientsession(hass, verify_ssl=verify_ssl)
    client = McHarborClient(session, url, api_key, verify_ssl=verify_ssl, user_agent=USER_AGENT)
    try:
        health = await client.get_health()
        about = await client.get_about()
        if not health.instance_id:
            raise CannotConnect
        if not version_supported(about.version):
            raise UnsupportedVersion(about.version)
        perms = await client.get_permissions()
        missing = missing_required(perms)
        if missing:
            raise MissingPermissions(missing)
        try:
            tier = await client.get_license_tier()
        except McHarborError:
            tier = None  # unreadable tier counts as unknown: refuse if the key is broad
        verdict = key_scope_verdict(perms, tier)
        if verdict is Verdict.REFUSE:
            raise KeyTooBroad
        environments = await client.get_environments()
    except McHarborAuthError:
        raise InvalidAuth from None
    except McHarborPermissionError as err:
        missing = [err.permission] if err.permission else list(REQUIRED_PERMISSIONS)
        raise MissingPermissions(missing) from None
    except McHarborCertificateError:
        _LOGGER.warning("McHarbor certificate could not be verified at %s", url)
        raise CertificateInvalid from None
    except McHarborError as err:
        _LOGGER.warning("Could not connect to McHarbor at %s: %s", url, _safe_reason(err))
        raise CannotConnect from None
    return ValidationResult(
        instance_id=health.instance_id,
        version=about.version,
        permissions=perms,
        tier=tier,
        verdict=verdict,
        environments=environments,
    )


def _safe_reason(err: McHarborError) -> str:
    """A loggable reason built only from fields the client sets, never the message text."""
    if isinstance(err, McHarborConnectionError) and err.reason:
        return err.reason
    if isinstance(err, McHarborApiError):
        return f"McHarbor answered HTTP {err.status}"
    return type(err).__name__


def _user_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_URL, default=defaults.get(CONF_URL, "")): str,
            vol.Required(CONF_API_KEY): _API_KEY_SELECTOR,
            vol.Required(CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, True)): bool,
        }
    )


def _env_choices(environments: list[Environment]) -> dict[str, str]:
    return {e.id: e.name or e.id for e in environments}


class _ValidatingMixin:
    """Shared validation-to-form-error mapping."""

    async def _validate(
        self, url: str, api_key: str, verify_ssl: bool
    ) -> tuple[ValidationResult | None, dict[str, str], dict[str, str]]:
        hass: HomeAssistant = self.hass  # type: ignore[attr-defined]
        placeholders: dict[str, str] = {}
        try:
            normalised = normalize_url(url)
        except ValueError:
            return None, {"base": "invalid_url"}, placeholders
        try:
            result = await validate_connection(hass, normalised, api_key, verify_ssl)
            return result, {}, placeholders
        except CertificateInvalid:
            error = "invalid_certificate"
        except CannotConnect:
            error = "cannot_connect"
        except InvalidAuth:
            error = "invalid_auth"
        except UnsupportedVersion as err:
            error = "unsupported_version"
            placeholders = {"version": _cap(err.version or "unknown"), "minimum": MIN_VERSION_TEXT}
        except MissingPermissions as err:
            error = "missing_permissions"
            placeholders = {"permissions": _cap(", ".join(err.missing))}
        except KeyTooBroad:
            error = "key_too_broad"
            placeholders = {"allowed": ", ".join(sorted(ALLOWED_PERMISSIONS))}
        except Exception:  # noqa: BLE001 - last resort, never show details to the user
            # The key is only a local variable of validate_connection, never in the message.
            _LOGGER.exception("Unexpected error validating McHarbor connection")
            error = "unknown"
        return None, {"base": error}, placeholders


class McHarborConfigFlow(_ValidatingMixin, ConfigFlow, domain=DOMAIN):
    """Handle the McHarbor config flow."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._url = ""
        self._api_key = ""
        self._verify_ssl = True
        self._environments: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> McHarborOptionsFlow:
        return McHarborOptionsFlow()

    # ---- first setup --------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            result, errors, placeholders = await self._validate(
                user_input[CONF_URL], user_input[CONF_API_KEY], user_input[CONF_VERIFY_SSL]
            )
            if result is not None:
                await self.async_set_unique_id(result.instance_id)
                self._abort_if_unique_id_configured()
                if not result.environments:
                    return self.async_abort(reason="no_environments")
                self._url = normalize_url(user_input[CONF_URL])
                self._api_key = user_input[CONF_API_KEY]
                self._verify_ssl = user_input[CONF_VERIFY_SSL]
                self._environments = _env_choices(result.environments)
                return await self.async_step_environments()
        return self.async_show_form(
            step_id="user",
            data_schema=_user_schema(user_input or {}),
            errors=errors,
            description_placeholders={
                "required": ", ".join(REQUIRED_PERMISSIONS),
                "example_url": "https://mcharbor.local:8705",
            }
            | placeholders,
        )

    async def async_step_environments(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_ENVIRONMENTS]:
                return self.async_create_entry(
                    title=urlsplit(self._url).hostname or self._url,
                    data={
                        CONF_URL: self._url,
                        CONF_API_KEY: self._api_key,
                        CONF_VERIFY_SSL: self._verify_ssl,
                    },
                    options={
                        CONF_ENVIRONMENTS: list(user_input[CONF_ENVIRONMENTS]),
                        CONF_UPDATE_INTERVAL_HOURS: DEFAULT_UPDATE_INTERVAL_HOURS,
                        CONF_ALERT_NOTIFICATIONS: DEFAULT_ALERT_NOTIFICATIONS,
                    },
                )
            errors["base"] = "no_environments_selected"
        return self.async_show_form(
            step_id="environments",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ENVIRONMENTS, default=list(self._environments)
                    ): cv.multi_select(self._environments)
                }
            ),
            errors=errors,
        )

    # ---- reauth -------------------------------------------------------

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            result, errors, placeholders = await self._validate(
                entry.data[CONF_URL], user_input[CONF_API_KEY], entry.data[CONF_VERIFY_SSL]
            )
            if result is not None:
                await self.async_set_unique_id(result.instance_id)
                self._abort_if_unique_id_mismatch(reason="wrong_instance")
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: user_input[CONF_API_KEY]}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_API_KEY): _API_KEY_SELECTOR}),
            errors=errors,
            description_placeholders={
                "url": entry.data[CONF_URL],
                "required": ", ".join(REQUIRED_PERMISSIONS),
            }
            | placeholders,
        )

    # ---- reconfigure --------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            result, errors, placeholders = await self._validate(
                user_input[CONF_URL], entry.data[CONF_API_KEY], user_input[CONF_VERIFY_SSL]
            )
            if result is not None:
                await self.async_set_unique_id(result.instance_id)
                self._abort_if_unique_id_mismatch(reason="wrong_instance")
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_URL: normalize_url(user_input[CONF_URL]),
                        CONF_VERIFY_SSL: user_input[CONF_VERIFY_SSL],
                    },
                )
        defaults = user_input or entry.data
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_URL, default=defaults[CONF_URL]): str,
                    vol.Required(CONF_VERIFY_SSL, default=defaults[CONF_VERIFY_SSL]): bool,
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )


_UNAVAILABLE = frozenset(
    {
        FeatureState.MISSING,
        FeatureState.NEEDS_SERVICE_ACCOUNT,
        FeatureState.NEEDS_NEWER_MCHARBOR,
    }
)

_FEATURE_PREFIX = "feature_"

# The words of the status table in the features step are translated, not built in code. The
# feature names are the toggle labels of that step (`feature_<key>` under `data`); the
# states are the options of the `feature_status` selector. No field uses that selector: it
# only holds the words, in the one place hassfest and translators already handle.
_NAME_KEY = f"component.{DOMAIN}.options.step.features.data.{_FEATURE_PREFIX}{{key}}"
_STATUS_KEY = f"component.{DOMAIN}.selector.feature_status.options.{{state}}"


def _clean_list(value: object) -> list[str]:
    """Stripped, non-empty, de-duplicated strings of a list field, in order."""
    if not isinstance(value, (list, tuple)):
        return []
    seen: dict[str, None] = {}
    for item in value:
        if isinstance(item, str) and item.strip():
            seen.setdefault(item.strip())
    return list(seen)


def _parse_phone_map(lines: list[str]) -> dict[str, str] | None:
    """`target=user` lines to a dict; None if a line is not of that form."""
    result: dict[str, str] = {}
    for line in lines:
        target, sep, user = line.partition("=")
        if not sep or not target.strip() or not user.strip():
            return None
        result[target.strip()] = user.strip()
    return result


def _has_duplicate_target(lines: list[str]) -> bool:
    """True if two `target=user` lines name the same target (the last would silently win)."""
    targets = [line.partition("=")[0].strip() for line in lines]
    return len(targets) != len(set(targets))


def _phone_map_by_id(hass: HomeAssistant, by_target: Mapping[str, str]) -> dict[str, str] | None:
    """`notify target -> user` to `mobile_app entry id -> user`, which is what is stored.

    None if a target is no phone of the mobile app, or two phones share its name: the name
    is the owner's to change, so it must point at exactly one phone to be turned into an id.
    """
    ids = phone_ids_by_target(hass)
    result: dict[str, str] = {}
    for target, user in by_target.items():
        found = ids.get(target, [])
        if len(found) != 1:
            return None
        result[found[0]] = user
    return result


def _phone_map_lines(hass: HomeAssistant, saved: Mapping[str, Any]) -> list[str]:
    """The stored map as `notify target=user` lines; a phone that is gone is left out."""
    targets = {phone.entry_id: phone.target for phone in async_phones(hass)}
    return [f"{targets[key]}={user}" for key, user in saved.items() if key in targets]


def _status_state(
    state: FeatureState, missing: frozenset[str], *, on: bool, any_of: bool = False
) -> str:
    """The `feature_status` option that names this state."""
    if state is FeatureState.MISSING:
        return "missing_any" if any_of else "missing"
    if state is FeatureState.NEEDS_SERVICE_ACCOUNT:
        return "needs_service_account"
    if state is FeatureState.NEEDS_NEWER_MCHARBOR:
        return "needs_newer_mcharbor"
    if state is FeatureState.NEEDS_TARGETS:
        return "waits_for_targets"
    if not on:
        return "off"
    if missing:
        return "on_read_only"
    return "on"


def _status_text(
    words: Mapping[str, str],
    state: FeatureState,
    missing: frozenset[str],
    *,
    on: bool,
    any_of: bool = False,
) -> str:
    name = _status_state(state, missing, on=on, any_of=any_of)
    template = words.get(_STATUS_KEY.format(state=name), name)
    try:
        return template.format(permissions=", ".join(sorted(missing)))
    except (KeyError, IndexError, ValueError):  # a broken translation must not break the form
        return template


class McHarborOptionsFlow(OptionsFlowWithReload):
    """Three steps, saved once at the end: what to follow, features, behaviour."""

    def __init__(self) -> None:
        self._perms: Permissions | None = None
        self._env_choices: dict[str, str] = {}
        self._snapshots: dict[str, Any] = {}
        # Draft options built up step by step; written only when the last step is done.
        self._draft: dict[str, Any] = {}

    # ---- context ------------------------------------------------------

    async def _load_context(self) -> None:
        entry = self.config_entry
        selected: list[str] = list(entry.options.get(CONF_ENVIRONMENTS, []))
        runtime = entry.runtime_data if entry.state is ConfigEntryState.LOADED else None
        if runtime is not None:
            self._perms = runtime.permissions
            self._snapshots = {
                env_id: coordinator.data
                for env_id, coordinator in runtime.environments.items()
                if coordinator.data is not None
            }
        data = entry.data
        try:
            result = await validate_connection(
                self.hass, data[CONF_URL], data[CONF_API_KEY], data[CONF_VERIFY_SSL]
            )
        except Exception as err:  # noqa: BLE001 - the form must still open
            _LOGGER.debug("Could not list environments: %s", type(err).__name__)
            self._env_choices = {env_id: env_id for env_id in selected}
            return
        self._perms = result.permissions
        self._env_choices = _env_choices(result.environments)

    def _counts(self, options: Mapping[str, Any]) -> tuple[str, str]:
        """Devices and entities setup creates for these options; "?" when not known."""
        if self._perms is None or not self._snapshots:
            return "?", "?"
        selection = Selection.from_options(options)
        wanted = set(options.get(CONF_ENVIRONMENTS, []))
        devices = entities = 0
        for env_id, snapshot in self._snapshots.items():
            if env_id not in wanted:
                continue
            enabled = entity_features(scoped_permissions(self._perms, env_id), options)
            counts = estimate([snapshot], selection, enabled)
            devices += counts.devices
            entities += counts.entities
        return str(devices), str(entities)

    def _known_names(self, kind: str) -> list[str]:
        names: set[str] = set()
        for snapshot in self._snapshots.values():
            if kind == CONF_STACKS:
                names.update(snapshot.stacks)
            else:
                names.update(c.name for c in snapshot.containers.values())
        return sorted(names)

    # ---- step 1: what to follow ---------------------------------------

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self._load_context()
        return await self.async_step_follow()

    async def async_step_follow(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        current = self.config_entry.options
        errors: dict[str, str] = {}
        values: Mapping[str, Any] = user_input if user_input is not None else current
        selected = list(values.get(CONF_ENVIRONMENTS, []))
        stacks = _clean_list(values.get(CONF_STACKS))
        containers = _clean_list(values.get(CONF_CONTAINERS))
        labels = _clean_list(values.get(CONF_LABELS))
        if user_input is not None:
            if not selected:
                errors["base"] = "no_environments_selected"
            elif any(parse_label(label) is None for label in labels):
                errors[CONF_LABELS] = "invalid_label"
            else:
                self._draft = {
                    CONF_ENVIRONMENTS: selected,
                    CONF_STACKS: stacks,
                    CONF_CONTAINERS: containers,
                    CONF_LABELS: labels,
                }
                return await self.async_step_features()

        choices = self._env_choices or {env_id: env_id for env_id in selected}

        def names(kind: str, chosen: list[str]) -> SelectSelector:
            return SelectSelector(
                SelectSelectorConfig(
                    options=sorted({*self._known_names(kind), *chosen}),
                    multiple=True,
                    custom_value=True,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ENVIRONMENTS, default=[e for e in selected if e in choices]
                ): cv.multi_select(choices),
                vol.Optional(CONF_STACKS, default=stacks): names(CONF_STACKS, stacks),
                vol.Optional(CONF_CONTAINERS, default=containers): names(
                    CONF_CONTAINERS, containers
                ),
                vol.Optional(CONF_LABELS, default=labels): TextSelector(
                    TextSelectorConfig(multiple=True)
                ),
            }
        )
        devices, entities = self._counts(current)
        return self.async_show_form(
            step_id="follow",
            data_schema=schema,
            errors=errors,
            description_placeholders={"devices": devices, "entities": entities},
        )

    # ---- step 2: features ---------------------------------------------

    def _feature_rows(self, perms: Permissions) -> list[tuple[Feature, FeatureResult, bool]]:
        """Each feature with its availability (ignoring the user's switch) and its switch."""
        options = self.config_entry.options
        all_on = {**options, CONF_FEATURES: {f.key: True for f in FEATURES}}
        rows = []
        for feature in FEATURES:
            available = feature_state(feature.key, perms, all_on)
            rows.append((feature, available, switched_on(feature.key, options)))
        return rows

    async def async_step_features(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        perms = self._perms
        if perms is None:  # the key's permissions are unknown: keep the features as they are
            return await self.async_step_behaviour()
        rows = self._feature_rows(perms)
        if user_input is not None:
            chosen: dict[str, bool] = dict(self.config_entry.options.get(CONF_FEATURES) or {})
            for feature, available, _on in rows:
                field = _FEATURE_PREFIX + feature.key
                if feature.toggle and available.state not in _UNAVAILABLE and field in user_input:
                    chosen.pop(feature.key, None)
                    if user_input[field] != feature.default:
                        chosen[feature.key] = user_input[field]
            self._draft[CONF_FEATURES] = chosen
            return await self.async_step_behaviour()

        options = self.config_entry.options
        language = self.hass.config.language
        words = {
            **await async_get_translations(self.hass, language, "options", [DOMAIN]),
            **await async_get_translations(self.hass, language, "selector", [DOMAIN]),
        }
        lines = []
        fields: dict[Any, Any] = {}
        for feature, available, on in rows:
            current = feature_state(feature.key, perms, options)
            if available.state in _UNAVAILABLE:
                text = _status_text(
                    words, available.state, available.missing, on=False, any_of=available.any_of
                )
            elif current.state is FeatureState.OFF_BY_USER or not on:
                text = _status_text(words, FeatureState.OFF_BY_USER, frozenset(), on=False)
            else:
                text = _status_text(
                    words, current.state, current.missing, on=True, any_of=current.any_of
                )
            name = words.get(_NAME_KEY.format(key=feature.key), feature.key)
            lines.append(f"- {name}: {text}")
            if feature.toggle and available.state not in _UNAVAILABLE:
                fields[vol.Optional(_FEATURE_PREFIX + feature.key, default=on)] = bool
        # What the saved features create for the selection from step 1.
        draft = {**options, **self._draft, CONF_FEATURES: options.get(CONF_FEATURES) or {}}
        devices, entities = self._counts(draft)
        return self.async_show_form(
            step_id="features",
            data_schema=vol.Schema(fields),
            description_placeholders={
                "devices": devices,
                "entities": entities,
                "status": "\n".join(lines),
            },
        )

    # ---- step 3: behaviour --------------------------------------------

    def _notify_choices(self, *saved: list[str]) -> list[str]:
        services = self.hass.services.async_services_for_domain("notify")
        found = {f"notify.{name}" for name in services if name.startswith("mobile_app_")}
        for chosen in saved:
            found.update(chosen)
        return sorted(found)

    async def async_step_behaviour(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        current = self.config_entry.options
        errors: dict[str, str] = {}
        supports_on_behalf = self._perms is not None and features_supports_on_behalf(self._perms)
        values: Mapping[str, Any] = user_input if user_input is not None else {}

        def pick(key: str, default: Any) -> Any:
            return values.get(key, current.get(key, default))

        notify = _clean_list(pick(CONF_NOTIFY_TARGETS, []))
        approvers = _clean_list(pick(CONF_APPROVER_TARGETS, []))
        identity = pick(CONF_APPROVAL_IDENTITY, IDENTITY_BASIC)
        saved_map = current.get(CONF_PHONE_MAP)
        map_lines = (
            _clean_list(values[CONF_PHONE_MAP])
            if CONF_PHONE_MAP in values
            else _phone_map_lines(self.hass, saved_map)
            if isinstance(saved_map, Mapping)
            else []
        )

        if user_input is not None:
            phone_map = _parse_phone_map(map_lines)
            stored = None if phone_map is None else _phone_map_by_id(self.hass, phone_map)
            if not set(approvers) <= set(notify):
                errors[CONF_APPROVER_TARGETS] = "approvers_not_in_targets"
            elif identity == IDENTITY_ON_BEHALF and not supports_on_behalf:
                errors[CONF_APPROVAL_IDENTITY] = "on_behalf_unsupported"
            elif phone_map is None:
                errors[CONF_PHONE_MAP] = "invalid_phone_map"
            elif _has_duplicate_target(map_lines):
                errors[CONF_PHONE_MAP] = "duplicate_phone_map"
            elif stored is None:
                errors[CONF_PHONE_MAP] = "unknown_phone"
            elif identity != IDENTITY_BASIC and not (
                approvers and all(target in phone_map for target in approvers)
            ):
                errors[CONF_PHONE_MAP] = "phone_map_required"
            else:
                options = {
                    **current,
                    **self._draft,
                    CONF_UPDATE_INTERVAL_HOURS: pick(
                        CONF_UPDATE_INTERVAL_HOURS, DEFAULT_UPDATE_INTERVAL_HOURS
                    ),
                    CONF_ALERT_NOTIFICATIONS: pick(
                        CONF_ALERT_NOTIFICATIONS, DEFAULT_ALERT_NOTIFICATIONS
                    ),
                    CONF_REMOVE_GONE_HOURS: pick(CONF_REMOVE_GONE_HOURS, DEFAULT_REMOVE_GONE_HOURS),
                    CONF_ASSIST: pick(CONF_ASSIST, ASSIST_FOLLOW),
                    CONF_NOTIFY_TARGETS: notify,
                    CONF_APPROVER_TARGETS: approvers,
                    CONF_UNLOCK_APPROVE: pick(CONF_UNLOCK_APPROVE, True),
                    CONF_UNLOCK_INSTALL: pick(CONF_UNLOCK_INSTALL, True),
                    CONF_APPROVAL_IDENTITY: identity,
                    CONF_PHONE_MAP: stored,
                }
                options.setdefault(CONF_FEATURES, {})
                return self.async_create_entry(data=options)

        targets = self._notify_choices(notify, approvers)
        identities = [
            mode for mode in IDENTITY_MODES if mode != IDENTITY_ON_BEHALF or supports_on_behalf
        ]

        def targets_selector() -> SelectSelector:
            return SelectSelector(
                SelectSelectorConfig(options=targets, multiple=True, mode=SelectSelectorMode.LIST)
            )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_UPDATE_INTERVAL_HOURS,
                    default=pick(CONF_UPDATE_INTERVAL_HOURS, DEFAULT_UPDATE_INTERVAL_HOURS),
                ): vol.All(
                    NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_UPDATE_INTERVAL_HOURS,
                            max=168,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Coerce(int),
                ),
                vol.Required(
                    CONF_ALERT_NOTIFICATIONS,
                    default=pick(CONF_ALERT_NOTIFICATIONS, DEFAULT_ALERT_NOTIFICATIONS),
                ): bool,
                vol.Required(
                    CONF_REMOVE_GONE_HOURS,
                    default=pick(CONF_REMOVE_GONE_HOURS, DEFAULT_REMOVE_GONE_HOURS),
                ): vol.All(
                    NumberSelector(
                        NumberSelectorConfig(
                            min=0,
                            max=MAX_REMOVE_GONE_HOURS,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="h",
                        )
                    ),
                    vol.Coerce(int),
                ),
                vol.Required(CONF_ASSIST, default=pick(CONF_ASSIST, ASSIST_FOLLOW)): (
                    SelectSelector(
                        SelectSelectorConfig(
                            options=list(ASSIST_MODES),
                            translation_key=CONF_ASSIST,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                ),
                vol.Optional(CONF_NOTIFY_TARGETS, default=notify): targets_selector(),
                vol.Optional(CONF_APPROVER_TARGETS, default=approvers): targets_selector(),
                vol.Required(
                    CONF_UNLOCK_APPROVE, default=pick(CONF_UNLOCK_APPROVE, True)
                ): bool,
                vol.Required(
                    CONF_UNLOCK_INSTALL, default=pick(CONF_UNLOCK_INSTALL, True)
                ): bool,
                vol.Required(CONF_APPROVAL_IDENTITY, default=identity): SelectSelector(
                    SelectSelectorConfig(
                        options=identities,
                        translation_key=CONF_APPROVAL_IDENTITY,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_PHONE_MAP, default=map_lines): TextSelector(
                    TextSelectorConfig(multiple=True)
                ),
            }
        )
        return self.async_show_form(step_id="behaviour", data_schema=schema, errors=errors)
