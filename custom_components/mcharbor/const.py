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
# Hours a container or stack must be gone before its device is removed; 0 is never.
CONF_REMOVE_GONE_HOURS = "remove_gone_hours"

# What to follow (see filters.py). Each is a list of strings; labels are "key=value".
# An absent or empty list means no restriction.
CONF_STACKS = "stacks"
CONF_CONTAINERS = "containers"
CONF_LABELS = "labels"

DEFAULT_UPDATE_INTERVAL_HOURS = 6
MIN_UPDATE_INTERVAL_HOURS = 1
DEFAULT_ALERT_NOTIFICATIONS = True
DEFAULT_REMOVE_GONE_HOURS = 0
MAX_REMOVE_GONE_HOURS = 8760

RESYNC_INTERVAL = timedelta(minutes=5)
FALLBACK_POLL_INTERVAL = timedelta(seconds=30)
# Retry cadence for the registry update checks after a failed check (not for actions).
UPDATE_RETRY_INTERVAL = timedelta(minutes=10)
ALERT_POLL_INTERVAL = timedelta(seconds=60)
HOST_POLL_INTERVAL = timedelta(seconds=60)
APPROVAL_POLL_INTERVAL = timedelta(seconds=30)

STACKS_REFETCH_DEBOUNCE = 2.0
# Entities registering for update checks arrive in a burst; one check serves them all.
UPDATE_CHECK_DEBOUNCE = 5.0

SSE_BACKOFF_MIN = 2.0
SSE_BACKOFF_MAX = 300.0
# Seconds allowed from opening the stream until the first "connected" frame.
SSE_CONNECT_TIMEOUT = 30.0

# The size caps (MAX_SSE_FRAME_BYTES, MAX_RESPONSE_BYTES) live in api/limits.py, because the
# api package must stay self-contained.

EVENT_ALERT = "mcharbor_alert"
EVENT_APPROVAL = "mcharbor_approval"

# Optional permission that adds the host sensors of an environment.
PERM_HOST_VIEW = "host.view"

# Permissions the API key must hold for the integration to work.
REQUIRED_PERMISSIONS = (
    "environments.view",
    "containers.view",
    "stacks.view",
    "events.view",
)

# The allowlist of permissions the key may hold lives in features.py (policy.ALLOWED_PERMISSIONS).

# License tiers: warn on these, refuse on those.
WARN_TIERS = ("homelab", "non_commercial", "unlicensed")
REFUSE_TIERS = ("commercial", "enterprise", "trial", "nfr")
