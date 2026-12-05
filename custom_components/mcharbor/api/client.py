"""Async client for the McHarbor REST API."""

from __future__ import annotations

import json as jsonlib
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp

from .errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborAuthError,
    McHarborConnectionError,
    McHarborPermissionError,
)
from .models import ApprovalHold

REASON_APPROVAL_REQUIRED = "approval_required"


def normalize_url(url: str) -> str:
    """Strip whitespace, a trailing slash and a trailing /api; require http(s) and a host."""
    url = url.strip().rstrip("/")
    if url.endswith("/api"):
        url = url[: -len("/api")].rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise ValueError("URL must start with http:// or https:// and include a host")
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
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": self._user_agent,
            "Accept": "application/json",
        }
        try:
            async with self._session.request(
                method,
                f"{self._base_url}{path}",
                headers=headers,
                params=params,
                json=json,
                ssl=self._verify_ssl,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                status = resp.status
                raw = await resp.read()
        except TimeoutError:
            raise McHarborConnectionError("request timed out") from None
        except aiohttp.ClientError as err:
            # Do not chain or echo the original text: it may contain request details.
            raise McHarborConnectionError(f"cannot connect: {type(err).__name__}") from None

        body = self._decode(raw)
        return self._unwrap(status, body)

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
        if status == 403:
            perm = data.get("permission") if isinstance(data, dict) else None
            raise McHarborPermissionError(
                "permission denied", perm if isinstance(perm, str) else None
            )
        if not 200 <= status < 300:
            raise McHarborApiError(f"HTTP {status}", status, code)
        if status == 204:
            return None
        if body is None:
            raise McHarborApiError("invalid response body", status, None)
        if body.get("success") is False:
            raise McHarborApiError(f"request failed ({code or 'no code'})", status, code)
        return data
