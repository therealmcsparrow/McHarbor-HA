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
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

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
    CONF_ALERT_NOTIFICATIONS,
    CONF_API_KEY,
    CONF_ENVIRONMENTS,
    CONF_REMOVE_GONE_HOURS,
    CONF_UPDATE_INTERVAL_HOURS,
    CONF_URL,
    CONF_VERIFY_SSL,
    DEFAULT_ALERT_NOTIFICATIONS,
    DEFAULT_REMOVE_GONE_HOURS,
    DEFAULT_UPDATE_INTERVAL_HOURS,
    DOMAIN,
    MAX_REMOVE_GONE_HOURS,
    MIN_MCHARBOR_VERSION,
    MIN_UPDATE_INTERVAL_HOURS,
    REQUIRED_PERMISSIONS,
    USER_AGENT,
)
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


class McHarborOptionsFlow(OptionsFlowWithReload):
    """Environments, update-check interval, alert notifications and device removal."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = self.config_entry.options
        selected: list[str] = list(current.get(CONF_ENVIRONMENTS, []))
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_ENVIRONMENTS]:
                return self.async_create_entry(data=user_input)
            errors["base"] = "no_environments_selected"
            selected = list(user_input[CONF_ENVIRONMENTS])

        choices = await self._available_environments(selected)
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ENVIRONMENTS, default=[e for e in selected if e in choices]
                ): cv.multi_select(choices),
                vol.Required(
                    CONF_UPDATE_INTERVAL_HOURS,
                    default=current.get(CONF_UPDATE_INTERVAL_HOURS, DEFAULT_UPDATE_INTERVAL_HOURS),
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
                    default=current.get(CONF_ALERT_NOTIFICATIONS, DEFAULT_ALERT_NOTIFICATIONS),
                ): bool,
                vol.Required(
                    CONF_REMOVE_GONE_HOURS,
                    default=current.get(CONF_REMOVE_GONE_HOURS, DEFAULT_REMOVE_GONE_HOURS),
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
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)

    async def _available_environments(self, selected: list[str]) -> dict[str, str]:
        """Environments the key can see now; falls back to the saved ones if unreachable."""
        data = self.config_entry.data
        try:
            result = await validate_connection(
                self.hass, data[CONF_URL], data[CONF_API_KEY], data[CONF_VERIFY_SSL]
            )
        except Exception as err:  # noqa: BLE001 - the form must still open
            _LOGGER.debug("Could not list environments: %s", type(err).__name__)
            return {env_id: env_id for env_id in selected}
        return _env_choices(result.environments)
