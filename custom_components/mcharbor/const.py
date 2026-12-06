"""Constants for the McHarbor integration."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

DOMAIN = "mcharbor"

# Oldest McHarbor server version the integration supports.
MIN_MCHARBOR_VERSION = (2026, 11, 0)

_MANIFEST_VERSION = json.loads(
    (Path(__file__).parent / "manifest.json").read_text(encoding="utf-8")
)["version"]
USER_AGENT = f"HomeAssistant-McHarbor/{_MANIFEST_VERSION}"

CONF_URL = "url"
CONF_API_KEY = "api_key"
CONF_VERIFY_SSL = "verify_ssl"
CONF_ENVIRONMENTS = "environments"
CONF_UPDATE_INTERVAL_HOURS = "update_interval_hours"
CONF_ALERT_NOTIFICATIONS = "alert_notifications"

DEFAULT_UPDATE_INTERVAL_HOURS = 6
MIN_UPDATE_INTERVAL_HOURS = 1
DEFAULT_ALERT_NOTIFICATIONS = True

RESYNC_INTERVAL = timedelta(minutes=5)
FALLBACK_POLL_INTERVAL = timedelta(seconds=30)
# Retry cadence for the registry update checks after a failed check (not for actions).
UPDATE_RETRY_INTERVAL = timedelta(minutes=10)
ALERT_POLL_INTERVAL = timedelta(seconds=60)
APPROVAL_POLL_INTERVAL = timedelta(seconds=30)

STACKS_REFETCH_DEBOUNCE = 2.0
# Entities registering for update checks arrive in a burst; one check serves them all.
UPDATE_CHECK_DEBOUNCE = 5.0

SSE_BACKOFF_MIN = 2.0
SSE_BACKOFF_MAX = 300.0
# Seconds allowed from opening the stream until the first "connected" frame.
SSE_CONNECT_TIMEOUT = 30.0

# Size caps: a hostile or broken server must not be able to grow Home Assistant's memory.
# One SSE line or frame, and everything buffered for one pending frame.
MAX_SSE_FRAME_BYTES = 1024 * 1024
# One REST response body.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

EVENT_ALERT = "mcharbor_alert"
EVENT_APPROVAL = "mcharbor_approval"

# Permissions the API key must hold for the integration to work.
REQUIRED_PERMISSIONS = (
    "environments.view",
    "containers.view",
    "stacks.view",
    "events.view",
)

# Allowlist of permissions the key may hold (key-scope policy).
ALLOWED_PERMISSIONS = (
    "environments.view",
    "containers.view",
    "containers.manage",
    "stacks.view",
    "stacks.manage",
    "events.view",
    "alerts.view",
    "account.self.manage",
    "host.view",
    "updates.view",
)

# License tiers: warn on these, refuse on those.
WARN_TIERS = ("homelab", "non_commercial", "unlicensed")
REFUSE_TIERS = ("commercial", "enterprise", "trial", "nfr")
