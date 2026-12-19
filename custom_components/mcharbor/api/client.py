"""Async client for the McHarbor REST API."""

from __future__ import annotations

import json as jsonlib
import logging
import re
from collections.abc import AsyncIterator
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import aiohttp

from .errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborAuthError,
    McHarborCertificateError,
    McHarborConnectionError,
    McHarborPermissionError,
)
from .limits import MAX_RESPONSE_BYTES
from .models import (
    About,
    AlertEvent,
    Approval,
    ApprovalHold,
    BackupRun,
    Container,
    ContainerStats,
    Environment,
    Health,
    HealthRecord,
    HostDisk,
    HostInfo,
    MaintenanceState,
    MaintenanceWindow,
    Permissions,
    Stack,
    UpdateInfo,
    _float,
    _opt_str,
)
from .sse import SseEvent, parse_sse

_LOGGER = logging.getLogger(__name__)

REASON_APPROVAL_REQUIRED = "approval_required"

STREAM_CONNECT_TIMEOUT = 15
MAX_ERROR_BODY = 65536  # read at most this much of an error body on the stream
READ_CHUNK = 65536
ACTION_TIMEOUT = 60
LONG_ACTION_TIMEOUT = 300
PAGE_SIZE = 100
MAX_PAGES = 50  # hard cap: 5000 rows, so a bad server cannot loop us forever
CONTAINER_ACTIONS = frozenset({"start", "stop", "restart"})
STACK_ACTIONS = frozenset({"up", "stop", "restart", "update"})


_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _reason(data: Any) -> str | None:
    """McHarbor's machine reason of a refusal (`data.reason`), only if it is a plain word."""
    value = data.get("reason") if isinstance(data, dict) else None
    return value if isinstance(value, str) and _REASON_RE.match(value) else None


def normalize_url(url: str) -> str:
    """Strip whitespace, a trailing slash and a trailing /api; require http(s) and a host."""
    url = url.strip().rstrip("/")
    if url.endswith("/api"):
        url = url[: -len("/api")].rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise ValueError("URL must start with http:// or https:// and include a host")
    # Never echo the URL here: it may hold the very credentials we reject.
    if "@" in parts.netloc:
        raise ValueError("URL must not contain a username or password")
    if parts.query or parts.fragment:
        raise ValueError("URL must not contain a query or fragment")
    return url


class McHarborClient:
    """Thin authenticated client. Methods for endpoints are added on top of _request."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        api_key: str,
        *,
        verify_ssl: bool = True,
        user_agent: str,
    ) -> None:
        self._session = session
        self._base_url = normalize_url(base_url)
        self._api_key = api_key
        self._verify_ssl = verify_ssl
        self._user_agent = user_agent

    @property
    def base_url(self) -> str:
        return self._base_url

    def __repr__(self) -> str:
        return f"McHarborClient(base_url={self._base_url!r})"

    @staticmethod
    def _path(*segments: str) -> str:
        """Build /api/<seg>/... with every segment percent-encoded."""
        return "/api/" + "/".join(quote(s, safe="") for s in segments)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: float = 15,
    ) -> Any:
        """Send a request and return the envelope's data, mapping failures to errors."""
        try:
            async with self._session.request(
                method,
                f"{self._base_url}{path}",
                headers=self._headers("application/json"),
                params=params,
                json=json,
                ssl=self._verify_ssl,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                status = resp.status
                raw = await self._read_capped(resp)
        except (TimeoutError, aiohttp.ClientError) as err:
            raise self._transport_error(err) from None

        body = self._decode(raw)
        return self._unwrap(status, body)

    @staticmethod
    async def _read_capped(resp: aiohttp.ClientResponse) -> bytes:
        """Read a body, stopping with a connection error once it passes the size cap."""
        too_large = McHarborConnectionError("response too large")
        if resp.content_length is not None and resp.content_length > MAX_RESPONSE_BYTES:
            raise too_large
        chunks: list[bytes] = []
        size = 0
        async for chunk in resp.content.iter_chunked(READ_CHUNK):
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise too_large
            chunks.append(chunk)
        return b"".join(chunks)

    async def stream_events(self, env_id: str) -> AsyncIterator[SseEvent]:
        """Yield Docker events for an environment until the server closes the stream.

        There is no total or read timeout: McHarbor sends no heartbeat, so a
        silent stream is normal. Only connecting is time-limited. The caller
        decides whether and when to reconnect.
        """
        try:
            async with self._session.get(
                f"{self._base_url}{self._path('events', 'stream')}",
                headers=self._headers("text/event-stream"),
                params={"env": env_id},
                ssl=self._verify_ssl,
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=STREAM_CONNECT_TIMEOUT),
            ) as resp:
                if resp.status != 200:
                    raw = await resp.content.read(MAX_ERROR_BODY)
                    # Raises for every error status; a 2xx that is not 200 is unexpected.
                    self._unwrap(resp.status, self._decode(raw))
                    raise McHarborApiError(f"unexpected HTTP {resp.status}", resp.status, None)
                async for event in parse_sse(resp.content):
                    yield event
        except (TimeoutError, aiohttp.ClientError, ValueError) as err:
            raise self._transport_error(err) from None

    # ---- helpers -------------------------------------------------------

    def _headers(self, accept: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": self._user_agent,
            "Accept": accept,
        }

    @staticmethod
    def _transport_error(err: Exception) -> McHarborConnectionError:
        """Map a transport failure to our error; its own text may hold request details."""
        if isinstance(err, TimeoutError):
            return McHarborConnectionError("request timed out", reason="timed out")
        if isinstance(err, aiohttp.ClientConnectorCertificateError):
            return McHarborCertificateError(
                "certificate could not be verified", reason="certificate not trusted"
            )
        reason = type(err).__name__
        os_error = getattr(err, "os_error", None)  # ClientConnectorError: refused, no route, DNS
        if isinstance(os_error, OSError) and os_error.strerror:
            reason = f"{reason}: {os_error.strerror}"
        return McHarborConnectionError(f"cannot connect: {reason}", reason=reason)

    @staticmethod
    def _dicts(data: Any) -> list[dict[str, Any]]:
        """Keep only the object entries of a list payload (None or junk gives [])."""
        if not isinstance(data, list):
            return []
        return [d for d in data if isinstance(d, dict)]

    async def _paginated(
        self, path: str, params: dict[str, Any], *, timeout: float = 15
    ) -> list[dict[str, Any]]:
        """Read every page of a McHarbor paginated list.

        Stops on an empty page, after the last reported page, or at MAX_PAGES,
        so a misbehaving server cannot make this loop forever.
        """
        items: list[dict[str, Any]] = []
        for page_no in range(1, MAX_PAGES + 1):
            data = await self._request(
                "GET",
                path,
                params={**params, "page": page_no, "per_page": PAGE_SIZE},
                timeout=timeout,
            )
            if not isinstance(data, dict):
                break
            rows = self._dicts(data.get("items"))
            if not rows:
                break
            items.extend(rows)
            total_pages = data.get("total_pages")
            if (
                isinstance(total_pages, int)
                and not isinstance(total_pages, bool)
                and page_no >= total_pages
            ):
                break
        else:
            _LOGGER.warning("Result truncated: %s hit the %d page limit", path, MAX_PAGES)
        return items

    # ---- instance ------------------------------------------------------

    async def get_about(self) -> About:
        return About.from_api(await self._request("GET", self._path("about")) or {})

    async def get_health(self) -> Health:
        return Health.from_api(await self._request("GET", self._path("health")) or {})

    async def get_license_tier(self) -> str | None:
        data = await self._request("GET", self._path("license", "status"))
        return _opt_str(data.get("tier")) if isinstance(data, dict) else None

    async def get_permissions(self) -> Permissions:
        data = await self._request("GET", self._path("auth", "me", "permissions"))
        return Permissions.from_api(data if isinstance(data, dict) else {})

    async def get_environments(self) -> list[Environment]:
        data = await self._request("GET", self._path("environments"))
        return [Environment.from_api(d) for d in self._dicts(data)]

    # ---- host ----------------------------------------------------------

    async def get_host_info(self, env_id: str) -> HostInfo:
        data = await self._request("GET", self._path("metrics", "host"), params={"env": env_id})
        return HostInfo.from_api(data if isinstance(data, dict) else {})

    async def get_host_disk(self, env_id: str) -> HostDisk:
        data = await self._request(
            "GET", self._path("metrics", "host", "fs"), params={"env": env_id}
        )
        return HostDisk.from_api(data if isinstance(data, dict) else {})

    # ---- containers ----------------------------------------------------

    async def get_containers(self, env_id: str) -> list[Container]:
        data = await self._request(
            "GET", self._path("containers"), params={"env": env_id, "all": "true"}
        )
        return [Container.from_api(d) for d in self._dicts(data)]

    async def get_container_stats(self, env_id: str) -> dict[str, ContainerStats]:
        data = await self._request(
            "GET", self._path("containers", "stats", "summary"), params={"env": env_id}
        )
        stats = (ContainerStats.from_api(d) for d in self._dicts(data))
        return {s.id: s for s in stats if s.id}

    async def container_action(
        self, env_id: str, container_id: str, action: Literal["start", "stop", "restart"]
    ) -> None:
        if action not in CONTAINER_ACTIONS:
            raise ValueError(f"unsupported container action: {action!r}")
        await self._request(
            "POST",
            self._path("containers", container_id, action),
            params={"env": env_id},
            timeout=ACTION_TIMEOUT,
        )

    async def recreate_container(self, env_id: str, container_id: str) -> None:
        """Pull the image and recreate the container (McHarbor's real update path)."""
        await self._request(
            "POST",
            self._path("containers", container_id, "recreate"),
            params={"env": env_id},
            json={"pullImage": True},
            timeout=LONG_ACTION_TIMEOUT,
        )

    async def check_container_updates(
        self, env_id: str, container_ids: list[str]
    ) -> dict[str, UpdateInfo]:
        if not container_ids:  # an empty list would mean "all containers" server-side
            return {}
        data = await self._request(
            "POST",
            self._path("containers", "check-updates"),
            params={"env": env_id},
            json={"containerIds": list(container_ids)},
            timeout=LONG_ACTION_TIMEOUT,
        )
        return {
            cid: UpdateInfo.from_api(d)
            for d in self._dicts(data)
            if (cid := _opt_str(d.get("containerId")))
        }

    async def get_health_summary(
        self, env_id: str, days: int = 7, limit: int = 500
    ) -> list[HealthRecord]:
        data = await self._request(
            "GET",
            self._path("containers", "health", "summary"),
            params={"env": env_id, "days": days, "limit": limit},
        )
        rows = data.get("containers") if isinstance(data, dict) else None
        observed = data.get("observedDays") if isinstance(data, dict) else None
        return [HealthRecord.from_api(d, _float(observed)) for d in self._dicts(rows)]

    # ---- backups and maintenance ---------------------------------------

    async def get_backup_runs(self, env_id: str) -> list[BackupRun]:
        data = await self._request(
            "GET", self._path("container-backups", "runs"), params={"env": env_id}
        )
        return [BackupRun.from_api(d) for d in self._dicts(data)]

    async def get_maintenance(self) -> list[MaintenanceState]:
        data = await self._request("GET", self._path("maintenance"))
        return [MaintenanceState.from_api(d) for d in self._dicts(data)]

    async def get_maintenance_windows(self, env_id: str) -> list[MaintenanceWindow]:
        data = await self._request("GET", self._path("maintenance", env_id, "windows"))
        return [MaintenanceWindow.from_api(d) for d in self._dicts(data)]

    # ---- stacks --------------------------------------------------------

    async def get_stacks(self, env_id: str) -> list[Stack]:
        data = await self._request("GET", self._path("stacks"), params={"env": env_id})
        return [Stack.from_api(d) for d in self._dicts(data)]

    async def stack_action(
        self, env_id: str, name: str, action: Literal["up", "stop", "restart", "update"]
    ) -> None:
        if action not in STACK_ACTIONS:
            raise ValueError(f"unsupported stack action: {action!r}")
        await self._request(
            "POST",
            self._path("stacks", name, action),
            params={"env": env_id},
            timeout=LONG_ACTION_TIMEOUT if action in ("up", "update") else ACTION_TIMEOUT,
        )

    async def check_stack_updates(self, env_id: str, names: list[str]) -> dict[str, UpdateInfo]:
        if not names:  # an empty list would mean "all stacks" server-side
            return {}
        data = await self._request(
            "POST",
            self._path("stacks", "check-updates"),
            params={"env": env_id},
            json={"stackNames": list(names)},
            timeout=LONG_ACTION_TIMEOUT,
        )
        return {
            sn: UpdateInfo.from_api(d)
            for d in self._dicts(data)
            if (sn := _opt_str(d.get("stackName")))
        }

    # ---- alerts and approvals -----------------------------------------

    async def get_firing_alerts(self) -> list[AlertEvent]:
        rows = await self._paginated(self._path("alerts", "events"), {"state": "firing"})
        return [AlertEvent.from_api(d) for d in rows]

    async def get_approval(self, approval_id: str) -> Approval:
        data = await self._request("GET", self._path("approvals", approval_id))
        return Approval.from_api(data if isinstance(data, dict) else {})

    async def get_approvals(self, status: str) -> list[Approval]:
        """Every approval request with this status (needs approvals.view or .decide)."""
        rows = await self._paginated(self._path("approvals"), {"status": status})
        return [Approval.from_api(d) for d in rows]

    async def decide_approval(
        self, approval_id: str, approve: bool, note: str, on_behalf_of: str | None = None
    ) -> Approval:
        """Approve or deny a request. `onBehalfOf` is sent only when given."""
        body: dict[str, Any] = {"approve": approve, "note": note}
        if on_behalf_of is not None:
            body["onBehalfOf"] = on_behalf_of
        data = await self._request(
            "POST",
            self._path("approvals", approval_id, "decide"),
            json=body,
            timeout=ACTION_TIMEOUT,
        )
        return Approval.from_api(data if isinstance(data, dict) else {})

    async def acknowledge_alert(self, rule_id: str, environment_id: str, subject_id: str) -> None:
        """Acknowledge a firing alert; `rule_id` is the alert rule's id, not the event's."""
        await self._request(
            "POST",
            self._path("alerts", rule_id, "acknowledge"),
            json={"environmentId": environment_id, "subjectId": subject_id},
            timeout=ACTION_TIMEOUT,
        )

    async def get_my_approvals(self, status: str) -> list[Approval]:
        rows = await self._paginated(self._path("approvals", "mine"), {"status": status})
        return [Approval.from_api(d) for d in rows]

    async def execute_approval(self, approval_id: str) -> None:
        """Replay an approved request. Raises if the replayed action itself failed."""
        data = await self._request(
            "POST",
            self._path("approvals", approval_id, "execute"),
            timeout=LONG_ACTION_TIMEOUT,
        )
        if isinstance(data, dict):
            result = data.get("resultStatus")
            if isinstance(result, int) and not isinstance(result, bool) and result >= 400:
                raise McHarborApiError(f"approved action failed (HTTP {result})", result, None)

    @staticmethod
    def _decode(raw: bytes) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            decoded = jsonlib.loads(raw)
        except ValueError:
            return None
        return decoded if isinstance(decoded, dict) else None

    @staticmethod
    def _unwrap(status: int, body: dict[str, Any] | None) -> Any:
        data = body.get("data") if body else None
        code = body.get("code") if body else None
        code = code if isinstance(code, str) else None

        held = isinstance(data, dict) and data.get("reason") == REASON_APPROVAL_REQUIRED
        if status == 202 and held:
            raise McHarborApprovalRequired(ApprovalHold.from_api(data))
        if status == 401:
            raise McHarborAuthError("invalid API key")
        reason = _reason(data)
        if status == 403:
            perm = data.get("permission") if isinstance(data, dict) else None
            raise McHarborPermissionError(
                "permission denied", perm if isinstance(perm, str) else None, reason
            )
        if not 200 <= status < 300:
            raise McHarborApiError(f"HTTP {status}", status, code, reason)
        if status == 204:
            return None
        if body is None:
            raise McHarborApiError("invalid response body", status, None)
        if body.get("success") is False:
            raise McHarborApiError(f"request failed ({code or 'no code'})", status, code)
        return data
