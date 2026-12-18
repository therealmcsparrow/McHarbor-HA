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

# Per-feature switches, {feature key: bool}; an absent key means the feature's default.
CONF_FEATURES = "features"

# How entities are exposed to voice assistants (hidden-by-integration default at creation).
CONF_ASSIST = "assist"
ASSIST_FOLLOW = "follow"
ASSIST_HIDE_CONTROLS = "hide_controls"
ASSIST_HIDE_ALL = "hide_all"
ASSIST_MODES = (ASSIST_FOLLOW, ASSIST_HIDE_CONTROLS, ASSIST_HIDE_ALL)

# Notify services ("notify.mobile_app_*") for alerts and updates, and the subset that may
# approve.
CONF_NOTIFY_TARGETS = "notify_targets"
CONF_APPROVER_TARGETS = "approver_targets"

# Phone unlock on the Approve and Install buttons of a notification (both on by default).
CONF_UNLOCK_APPROVE = "unlock_approve"
CONF_UNLOCK_INSTALL = "unlock_install"

# Who McHarbor records as the approver, see spec section 10 (D2).
CONF_APPROVAL_IDENTITY = "approval_identity"
IDENTITY_BASIC = "basic"
IDENTITY_PHONE_MAP = "phone_map"
IDENTITY_ON_BEHALF = "on_behalf"
IDENTITY_MODES = (IDENTITY_BASIC, IDENTITY_PHONE_MAP, IDENTITY_ON_BEHALF)
# Notify target -> McHarbor user name.
CONF_PHONE_MAP = "phone_map"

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
HEALTH_POLL_INTERVAL = timedelta(minutes=15)
# Each backup read returns up to 1000 rows and runs recovery on the server.
BACKUP_POLL_INTERVAL = timedelta(minutes=10)
MAINTENANCE_POLL_INTERVAL = timedelta(seconds=60)
MAINTENANCE_WINDOWS_INTERVAL = timedelta(minutes=15)
# Days of history in the health summary, and the most rows asked for.
HEALTH_DAYS = 7
HEALTH_LIMIT = 500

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
# One audit event per action call (services and, later, phone buttons).
EVENT_ACTION = "mcharbor_action"
ACTION_SOURCE_SERVICE = "action"
ACTION_SOURCE_NOTIFICATION = "notification"
# Most phone-button tokens one config entry keeps open; the oldest go first.
MAX_OPEN_TOKENS = 200
ACTION_RESULT_DONE = "done"
ACTION_RESULT_HELD = "held"
ACTION_RESULT_DENIED = "denied"
ACTION_RESULT_FAILED = "failed"
# A phone button whose request, alert or update was gone by the time it was tapped.
ACTION_RESULT_EXPIRED = "expired"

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
