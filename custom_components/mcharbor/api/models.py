"""Typed models for McHarbor API payloads."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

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

    @classmethod
    def from_api(cls, d: dict) -> Permissions:
        return cls(
            permissions=frozenset(d.get("permissions") or []),
            wildcard=bool(d.get("wildcard", False)),
            environments={
                env: frozenset(perms or []) for env, perms in (d.get("environments") or {}).items()
            },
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
        name = names[0].lstrip("/") if names else cid
        return cls(
            id=cid,
            name=name,
            image=str(d.get("Image", "")),
            state=str(d.get("State", "")),
            status=str(d.get("Status", "")),
            labels=dict(d.get("Labels") or {}),
            stack_name=_opt_str(d.get("StackName")),
            protected=bool(d.get("Protected", False)),
        )

    @property
    def health(self) -> str | None:
        m = _HEALTH_RE.search(self.status)
        return m.group(1) if m else None

    @property
    def transient(self) -> bool:
        """True for a name that only exists while a container is being recreated."""
        return is_transient_name(self.name, self.id)


# McHarbor's recreate renames the old container to `<name>-old-<unix time>` and
# creates the replacement as `mcharbor-recreate-<short id>-<operation>` before giving
# it the original name. Docker Compose renames the old one to `<short id>_<name>`.
_RECREATE_PREFIX = "mcharbor-recreate-"
_OLD_SUFFIX_RE = re.compile(r"-old-\d{9,}$")
_SHORT_ID_LEN = 12


def is_transient_name(name: str, container_id: str = "") -> bool:
    """True for a temporary name a container only has during a recreate."""
    if name.startswith(_RECREATE_PREFIX) or _OLD_SUFFIX_RE.search(name):
        return True
    short = container_id[:_SHORT_ID_LEN]
    return len(short) == _SHORT_ID_LEN and name.startswith(f"{short}_")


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
class UpdateInfo:
    update_available: bool
    current: str | None
    remote: str | None
    # Why the check failed (e.g. registry rate limit). A failed check is not "up to date".
    error: str | None = None

    @classmethod
    def from_api(cls, d: dict) -> UpdateInfo:
        error = _opt_str(d.get("error"))
        if error is None:
            # Stack results carry errors per service, not on the stack itself.
            services = d.get("services")
            if isinstance(services, list):
                for svc in services:
                    if isinstance(svc, dict) and (error := _opt_str(svc.get("error"))):
                        break
        return cls(
            update_available=bool(d.get("updateAvailable", False)),
            current=_opt_str(d.get("currentDigest") or d.get("currentVersion")),
            remote=_opt_str(d.get("remoteDigest") or d.get("latestVersion")),
            error=error,
        )
