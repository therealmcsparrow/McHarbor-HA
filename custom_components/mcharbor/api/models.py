"""Typed models for McHarbor API payloads."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .status import COMPOSE_PROJECT_LABEL

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")
_HEALTH_RE = re.compile(r"\((?:health:\s*)?(healthy|unhealthy|starting)\)")


def parse_version(v: str) -> tuple[int, int, int] | None:
    """Parse 'YYYY.M.P' (optional leading v, optional suffix); None if unparseable."""
    m = _VERSION_RE.match((v or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _int(value: Any) -> int:
    """Parse an int defensively: anything unusable becomes 0."""
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _float(value: Any) -> float | None:
    """Parse a finite float; anything unusable becomes None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass(frozen=True)
class About:
    version: str

    @classmethod
    def from_api(cls, d: dict) -> About:
        return cls(version=str(d.get("version", "")))


@dataclass(frozen=True)
class Health:
    instance_id: str

    @classmethod
    def from_api(cls, d: dict) -> Health:
        return cls(instance_id=str(d.get("instanceId", "")))


@dataclass(frozen=True)
class Permissions:
    permissions: frozenset[str]
    wildcard: bool
    environments: dict[str, frozenset[str]] = field(default_factory=dict)
    # "user" or "service". A McHarbor without the field is older than the service
    # account support, so it counts as a plain user.
    kind: str = "user"
    # Capabilities the server announces; absent on a server that does not.
    features: frozenset[str] = frozenset()

    @classmethod
    def from_api(cls, d: dict) -> Permissions:
        raw_features = d.get("features")
        return cls(
            permissions=frozenset(d.get("permissions") or []),
            wildcard=bool(d.get("wildcard", False)),
            environments={
                env: frozenset(perms or []) for env, perms in (d.get("environments") or {}).items()
            },
            kind=_opt_str(d.get("kind")) or "user",
            features=frozenset(
                f for f in raw_features if isinstance(f, str)
            ) if isinstance(raw_features, list) else frozenset(),
        )

    def has(self, perm: str, env_id: str | None = None) -> bool:
        if self.wildcard or perm in self.permissions:
            return True
        if env_id is not None:
            return perm in self.environments.get(env_id, frozenset())
        return False


@dataclass(frozen=True)
class Environment:
    id: str
    name: str
    is_active: bool
    agent_status: str | None

    @classmethod
    def from_api(cls, d: dict) -> Environment:
        return cls(
            id=str(d.get("id", "")),
            name=str(d.get("name", "")),
            is_active=bool(d.get("isActive", False)),
            agent_status=_opt_str(d.get("agentStatus")),
        )

    @property
    def connected(self) -> bool:
        return self.is_active and self.agent_status != "disconnected"


@dataclass(frozen=True)
class Container:
    id: str
    name: str
    image: str
    state: str
    status: str
    labels: dict[str, str]
    stack_name: str | None
    protected: bool

    @classmethod
    def from_api(cls, d: dict) -> Container:
        names = d.get("Names") or []
        cid = str(d.get("Id", ""))
        # A legacy link adds `/<other container>/<alias>`; the own name has one slash.
        # Docker lists a container it is removing without any name.
        own = next((n for n in names if "/" not in n.lstrip("/")), None)
        name = own.lstrip("/") if own else cid
        labels = dict(d.get("Labels") or {})
        return cls(
            id=cid,
            name=name,
            image=str(d.get("Image", "")),
            state=str(d.get("State", "")),
            status=str(d.get("Status", "")),
            labels=labels,
            # McHarbor sends StackName only for a container linked to a stack by hand,
            # and loses that link when the container is recreated under a new id.
            stack_name=_opt_str(d.get("StackName")) or _opt_str(labels.get(COMPOSE_PROJECT_LABEL)),
            protected=bool(d.get("Protected", False)),
        )

    @property
    def health(self) -> str | None:
        m = _HEALTH_RE.search(self.status)
        return m.group(1) if m else None

    @property
    def transient(self) -> bool:
        """True for a container, or a name of one, that only exists for a short task."""
        return self.helper or is_transient_name(self.name)

    @property
    def helper(self) -> bool:
        """True for a short-lived helper, which often has a random name.

        McHarbor runs them around updates (bind path checks, image scans, secret
        volumes, host commands); `docker compose run` makes one-off containers.
        """
        return (
            not _HELPER_LABELS.isdisjoint(self.labels)
            or str(self.labels.get(_ONEOFF_LABEL)).lower() == "true"
        )


_HELPER_LABELS = frozenset(
    {"com.mcharbor.helper", "com.mcharbor.secret-volume", "com.mcharbor.sbom-runner"}
)
_ONEOFF_LABEL = "com.docker.compose.oneoff"


# McHarbor's recreate renames the old container to `<name>-old-<unix time>` and
# creates the replacement as `mcharbor-recreate-<short id>-<operation>` before giving
# it the original name. Docker Compose v2 creates the replacement as
# `<short id of the container it replaces>_<name>` and renames it once the old one is
# removed; Compose v1 renamed the old one to `<its own short id>_<name>`. McHarbor's
# self-update and agent recreate run short-lived helper containers.
_RECREATE_PREFIX = "mcharbor-recreate-"
_HELPER_PREFIXES = ("mcharbor-compose-helper-", "mcharbor-agent-recreate-helper-")
_OLD_SUFFIX_RE = re.compile(r"-old-\d{9,}$")
_SHORT_ID_PREFIX_RE = re.compile(r"^[0-9a-f]{12}_(?=.)")
_FULL_ID_RE = re.compile(r"^[0-9a-f]{64}$")  # a container without a name


def is_transient_name(name: str) -> bool:
    """True for a temporary name a container only has during a recreate or update."""
    return (
        name.startswith(_RECREATE_PREFIX)
        or name.startswith(_HELPER_PREFIXES)
        or _OLD_SUFFIX_RE.search(name) is not None
        or _SHORT_ID_PREFIX_RE.match(name) is not None
        or _FULL_ID_RE.match(name) is not None
    )


def recreated_name(name: str) -> str | None:
    """The real name behind a recreate's temporary one; None if it holds none."""
    for pattern in (_OLD_SUFFIX_RE, _SHORT_ID_PREFIX_RE):
        real = pattern.sub("", name)
        if real != name:
            return real or None
    return None


@dataclass(frozen=True)
class ContainerStats:
    id: str
    cpu_percent: float
    mem_percent: float

    @classmethod
    def from_api(cls, d: dict) -> ContainerStats:
        return cls(
            id=str(d.get("id", "")),
            cpu_percent=float(d.get("cpuPercent") or 0.0),
            mem_percent=float(d.get("memPercent") or 0.0),
        )


@dataclass(frozen=True)
class HostInfo:
    """The Docker host of one environment (`/metrics/host`)."""

    cpu_percent: float | None
    mem_percent: float | None
    mem_used: int | None
    mem_total: int | None
    cpus: int | None
    load1: float | None
    load5: float | None
    load15: float | None
    docker_version: str | None
    os: str | None
    architecture: str | None
    kernel_version: str | None
    hostname: str | None
    uptime: int | None  # seconds since the host booted

    @classmethod
    def from_api(cls, d: dict) -> HostInfo:
        return cls(
            cpu_percent=_float(d.get("cpuPercent")),
            mem_percent=_float(d.get("memPercent")),
            mem_used=_opt_int(d.get("memUsed")),
            mem_total=_opt_int(d.get("memTotal")),
            cpus=_opt_int(d.get("ncpu")),
            load1=_float(d.get("load1")),
            load5=_float(d.get("load5")),
            load15=_float(d.get("load15")),
            docker_version=_opt_str(d.get("serverVersion")),
            os=_opt_str(d.get("os")),
            architecture=_opt_str(d.get("architecture")),
            kernel_version=_opt_str(d.get("kernelVersion")),
            hostname=_opt_str(d.get("hostname")),
            uptime=_opt_int(d.get("uptime")),
        )


@dataclass(frozen=True)
class HostDisk:
    """Use of the host filesystem that holds the Docker data root (`/metrics/host/fs`)."""

    state: str  # ok, stale, unknown or unsupported
    path: str | None
    used: int | None
    total: int | None
    percent: float | None

    @classmethod
    def from_api(cls, d: dict) -> HostDisk:
        return cls(
            state=str(d.get("state") or "unknown"),
            path=_opt_str(d.get("path")),
            used=_opt_int(d.get("usedBytes")),
            total=_opt_int(d.get("totalBytes")),
            percent=_float(d.get("percent")),
        )

    @property
    def known(self) -> bool:
        """True when the reading is usable (fresh or recently fresh)."""
        return self.state in ("ok", "stale") and self.percent is not None


@dataclass(frozen=True)
class StackService:
    name: str
    container_id: str | None
    status: str
    image: str

    @classmethod
    def from_api(cls, d: dict) -> StackService:
        return cls(
            name=str(d.get("name", "")),
            container_id=_opt_str(d.get("containerId")),
            status=str(d.get("status", "")),
            image=str(d.get("image", "")),
        )


@dataclass(frozen=True)
class Stack:
    id: str
    name: str
    environment_id: str | None
    status: str
    type: str
    services: tuple[StackService, ...]
    protected: bool

    @classmethod
    def from_api(cls, d: dict) -> Stack:
        return cls(
            id=str(d.get("id", "")),
            name=str(d.get("name", "")),
            environment_id=_opt_str(d.get("environmentId")),
            status=str(d.get("status", "")),
            type=str(d.get("type", "")),
            services=tuple(StackService.from_api(s) for s in (d.get("services") or [])),
            protected=bool(d.get("protected", False)),
        )


@dataclass(frozen=True)
class AlertEvent:
    id: str
    alert_id: str
    alert_name: str
    environment_id: str | None
    subject_name: str
    state: str
    severity: str
    message: str
    created_at: str
    # What the alert fired for; without it (and an environment) it cannot be acknowledged.
    subject_id: str | None = None

    @classmethod
    def from_api(cls, d: dict) -> AlertEvent:
        return cls(
            id=str(d.get("id", "")),
            alert_id=str(d.get("alertId", "")),
            alert_name=str(d.get("alertName", "")),
            environment_id=_opt_str(d.get("environmentId")),
            subject_name=str(d.get("subjectName", "")),
            state=str(d.get("state", "")),
            severity=str(d.get("severity", "")),
            message=str(d.get("message", "")),
            created_at=str(d.get("createdAt", "")),
            subject_id=_opt_str(d.get("subjectId")),
        )


@dataclass(frozen=True)
class Approval:
    id: str
    status: str
    category: str
    environment_id: str | None
    method: str
    path: str
    resource_name: str
    expires_at: datetime | None
    result_status: int | None
    result_code: str
    requester_id: str | None = None
    requester_name: str = ""
    required_approvers: int = 0
    approvals_count: int = 0

    @classmethod
    def from_api(cls, d: dict) -> Approval:
        rs = d.get("resultStatus")
        return cls(
            id=str(d.get("id", "")),
            status=str(d.get("status", "")),
            category=str(d.get("category", "")),
            environment_id=_opt_str(d.get("environmentId")),
            method=str(d.get("method", "")),
            path=str(d.get("path", "")),
            resource_name=str(d.get("resourceName", "")),
            expires_at=_dt(d.get("expiresAt")),
            result_status=rs if isinstance(rs, int) else None,
            result_code=str(d.get("resultCode") or ""),
            requester_id=_opt_str(d.get("requesterId")),
            requester_name=str(d.get("requesterName") or ""),
            required_approvers=_int(d.get("requiredApprovers")),
            approvals_count=_int(d.get("approvalsCount")),
        )


@dataclass(frozen=True)
class HealthRecord:
    """One container's availability over a window (`/containers/health/summary`)."""

    container_id: str
    container_name: str
    environment_id: str | None
    uptime_percent: float | None
    healthy_percent: float | None
    downtime_minutes: float | None
    outages: int
    transitions: int
    has_healthcheck: bool
    last_failure_at: datetime | None
    current_state: str | None
    current_health: str | None
    # Days the server had samples for, from the response around the rows (same for all).
    observed_days: float | None = None

    @classmethod
    def from_api(cls, d: dict, observed_days: float | None = None) -> HealthRecord:
        return cls(
            container_id=str(d.get("containerId", "")),
            container_name=str(d.get("containerName", "")),
            environment_id=_opt_str(d.get("environmentId")),
            uptime_percent=_float(d.get("uptimePercent")),
            healthy_percent=_float(d.get("healthyPercent")),
            downtime_minutes=_float(d.get("downtimeMinutes")),
            outages=_int(d.get("outages")),
            transitions=_int(d.get("transitions")),
            has_healthcheck=bool(d.get("hasHealthcheck", False)),
            last_failure_at=_dt(d.get("lastFailureAt")),
            current_state=_opt_str(d.get("currentState")),
            current_health=_opt_str(d.get("currentHealth")),
            observed_days=observed_days,
        )


@dataclass(frozen=True)
class BackupRun:
    """One container backup or restore run (`/container-backups/runs`)."""

    id: str
    plan_name: str | None
    operation: str
    environment_id: str | None
    container_id: str
    container_name: str | None
    status: str
    archive_size: int
    error: str | None
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int

    @classmethod
    def from_api(cls, d: dict) -> BackupRun:
        return cls(
            id=str(d.get("id", "")),
            plan_name=_opt_str(d.get("planName")),
            operation=str(d.get("operation", "")),
            environment_id=_opt_str(d.get("environmentId")),
            container_id=str(d.get("containerId", "")),
            container_name=_opt_str(d.get("containerName")),
            status=str(d.get("status", "")),
            archive_size=_int(d.get("archiveSize")),
            error=_opt_str(d.get("error")),
            started_at=_dt(d.get("startedAt")),
            completed_at=_dt(d.get("completedAt")),
            duration_ms=_int(d.get("durationMs")),
        )


@dataclass(frozen=True)
class MaintenanceState:
    """An environment that is in maintenance (`/maintenance`)."""

    environment_id: str
    reason: str
    until: datetime | None
    source: str
    window_id: str | None
    started_by: str
    started_at: datetime | None

    @classmethod
    def from_api(cls, d: dict) -> MaintenanceState:
        return cls(
            environment_id=str(d.get("environmentId", "")),
            reason=str(d.get("reason") or ""),
            until=_dt(d.get("until")),
            source=str(d.get("source") or ""),
            window_id=_opt_str(d.get("windowId")),
            started_by=str(d.get("startedBy") or ""),
            started_at=_dt(d.get("startedAt")),
        )


@dataclass(frozen=True)
class MaintenanceWindow:
    """A recurring maintenance window; only the next run is given."""

    id: str
    environment_id: str | None
    name: str
    cron: str
    duration_minutes: int
    reason: str
    enabled: bool
    next_run_at: datetime | None

    @classmethod
    def from_api(cls, d: dict) -> MaintenanceWindow:
        return cls(
            id=str(d.get("id", "")),
            environment_id=_opt_str(d.get("environmentId")),
            name=str(d.get("name") or ""),
            cron=str(d.get("cron") or ""),
            duration_minutes=_int(d.get("durationMinutes")),
            reason=str(d.get("reason") or ""),
            enabled=bool(d.get("enabled", False)),
            next_run_at=_dt(d.get("nextRunAt")),
        )


@dataclass(frozen=True)
class ApprovalHold:
    approval_id: str
    category: str
    required_approvers: int
    expires_at: datetime | None

    @classmethod
    def from_api(cls, d: dict) -> ApprovalHold:
        return cls(
            approval_id=str(d.get("approvalId", "")),
            category=str(d.get("category", "")),
            required_approvers=_int(d.get("requiredApprovers")),
            expires_at=_dt(d.get("expiresAt")),
        )


@dataclass(frozen=True)
class ServiceUpdate:
    """The update-check result for one service of a stack."""

    name: str
    container_id: str | None
    image: str | None
    current: str | None
    remote: str | None
    update_available: bool

    @classmethod
    def from_api(cls, d: dict) -> ServiceUpdate:
        return cls(
            name=str(d.get("serviceName") or ""),
            container_id=_opt_str(d.get("containerId")),
            image=_opt_str(d.get("image")),
            current=_opt_str(d.get("currentDigest")),
            remote=_opt_str(d.get("remoteDigest")),
            update_available=bool(d.get("updateAvailable", False)),
        )


@dataclass(frozen=True)
class UpdateInfo:
    update_available: bool
    current: str | None
    remote: str | None
    # Why the check failed (e.g. registry rate limit). A failed check is not "up to date".
    error: str | None = None
    # The image reference the check looked at (containers).
    image: str | None = None
    # Per-service results (stacks).
    services: tuple[ServiceUpdate, ...] = ()

    @classmethod
    def from_api(cls, d: dict) -> UpdateInfo:
        error = _opt_str(d.get("error"))
        raw = d.get("services")
        services = tuple(
            ServiceUpdate.from_api(svc) for svc in raw if isinstance(svc, dict)
        ) if isinstance(raw, list) else ()
        if error is None and isinstance(raw, list):
            # Stack results carry errors per service, not on the stack itself.
            for svc in raw:
                if isinstance(svc, dict) and (error := _opt_str(svc.get("error"))):
                    break
        return cls(
            update_available=bool(d.get("updateAvailable", False)),
            current=_opt_str(d.get("currentDigest") or d.get("currentVersion")),
            remote=_opt_str(d.get("remoteDigest") or d.get("latestVersion")),
            error=error,
            image=_opt_str(d.get("image")),
            services=services,
        )
