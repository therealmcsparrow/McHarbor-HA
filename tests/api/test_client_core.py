"""Tests for the API client core.

HTTP is faked with a small in-file session double. aioresponses 0.7.9 cannot build
responses against the aiohttp (3.14) that Home Assistant ships, so it is not used.
"""

from __future__ import annotations

import json as jsonlib
from typing import Any

import aiohttp
import pytest

from custom_components.mcharbor.api import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborAuthError,
    McHarborClient,
    McHarborConnectionError,
    McHarborError,
    McHarborPermissionError,
    normalize_url,
)
from custom_components.mcharbor.api.models import About

BASE = "https://mch.lan"
KEY = "mch_secret"


class _Response:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self) -> _Response:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeSession:
    """Records requests and answers from a per-(method, url) script."""

    def __init__(self) -> None:
        self._script: dict[tuple[str, str], Any] = {}
        self.calls: list[dict[str, Any]] = []

    def add(
        self,
        method: str,
        url: str,
        *,
        status: int = 200,
        payload: Any = None,
        body: bytes | str | None = None,
        exc: BaseException | None = None,
    ) -> None:
        if body is None:
            raw = b"" if payload is None else jsonlib.dumps(payload).encode()
        else:
            raw = body.encode() if isinstance(body, str) else body
        self._script[(method.upper(), url)] = (_Response(status, raw), exc)

    def request(self, method: str, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"method": method, "url": url, **kwargs})
        response, exc = self._script[(method.upper(), url)]
        if exc is not None:
            raise exc
        return response


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def client(session: FakeSession) -> McHarborClient:
    return McHarborClient(session, BASE, KEY, user_agent="HomeAssistant-McHarbor/test")


def test_normalize_url_strips_slash_and_api():
    assert normalize_url(" https://mch.lan/ ") == "https://mch.lan"
    assert normalize_url("https://mch.lan:8443/api/") == "https://mch.lan:8443"
    assert normalize_url("http://mch.lan/api") == "http://mch.lan"


@pytest.mark.parametrize("bad", ["mch.lan:8080", "ftp://mch.lan", "https://", "", "   "])
def test_normalize_url_requires_scheme_and_host(bad):
    with pytest.raises(ValueError):
        normalize_url(bad)


async def test_request_sends_auth_and_user_agent(session, client):
    session.add("GET", f"{BASE}/api/about", payload={"success": True, "data": {}})
    await client._request("GET", "/api/about")
    (call,) = session.calls
    assert call["headers"]["Authorization"] == f"Bearer {KEY}"
    assert call["headers"]["User-Agent"] == "HomeAssistant-McHarbor/test"
    assert call["ssl"] is True
    assert call["timeout"].total == 15


async def test_verify_ssl_false_passes_ssl_false(session):
    session.add("GET", f"{BASE}/api/about", payload={"success": True, "data": {}})
    c = McHarborClient(session, BASE, KEY, verify_ssl=False, user_agent="ua")
    await c._request("GET", "/api/about", timeout=3)
    assert session.calls[0]["ssl"] is False
    assert session.calls[0]["timeout"].total == 3


async def test_envelope_returns_data(session, client):
    session.add(
        "GET", f"{BASE}/api/about", payload={"success": True, "data": {"version": "2026.12.1"}}
    )
    data = await client._request("GET", "/api/about")
    assert About.from_api(data) == About("2026.12.1")


async def test_query_params_and_json_body(session, client):
    session.add("POST", f"{BASE}/api/x", payload={"success": True, "data": {"ok": 1}})
    assert await client._request("POST", "/api/x", params={"a": "1"}, json={"b": 2}) == {"ok": 1}
    assert session.calls[0]["json"] == {"b": 2}
    assert session.calls[0]["params"] == {"a": "1"}


async def test_204_returns_none(session, client):
    session.add("DELETE", f"{BASE}/api/x", status=204)
    assert await client._request("DELETE", "/api/x") is None


async def test_401_raises_auth_error(session, client):
    session.add("GET", f"{BASE}/api/x", status=401, payload={"success": False})
    with pytest.raises(McHarborAuthError):
        await client._request("GET", "/api/x")


async def test_403_raises_permission_error_with_name(session, client):
    session.add(
        "GET",
        f"{BASE}/api/x",
        status=403,
        payload={
            "success": False,
            "error": "You do not have permission to perform this action",
            "code": "err.rbac.permission_denied",
            "data": {"permission": "stacks.manage"},
        },
    )
    with pytest.raises(McHarborPermissionError) as e:
        await client._request("GET", "/api/x")
    assert e.value.permission == "stacks.manage"


async def test_403_without_permission_name(session, client):
    # The real McHarbor 403 body carries only a code and a translated message.
    session.add(
        "GET",
        f"{BASE}/api/x",
        status=403,
        payload={"success": False, "code": "err.rbac.permission_denied"},
    )
    with pytest.raises(McHarborPermissionError) as e:
        await client._request("GET", "/api/x")
    assert e.value.permission is None


async def test_500_raises_api_error_with_code(session, client):
    session.add(
        "GET",
        f"{BASE}/api/x",
        status=500,
        payload={"success": False, "error": "boom", "code": "err.internal"},
    )
    with pytest.raises(McHarborApiError) as e:
        await client._request("GET", "/api/x")
    assert e.value.status == 500
    assert e.value.code == "err.internal"


async def test_non_json_error_body(session, client):
    session.add("GET", f"{BASE}/api/x", status=502, body="<html>bad gateway</html>")
    with pytest.raises(McHarborApiError) as e:
        await client._request("GET", "/api/x")
    assert e.value.status == 502
    assert e.value.code is None


async def test_success_false_on_200_raises_api_error(session, client):
    session.add("GET", f"{BASE}/api/x", payload={"success": False, "code": "err.bad"})
    with pytest.raises(McHarborApiError) as e:
        await client._request("GET", "/api/x")
    assert e.value.code == "err.bad"


async def test_invalid_json_on_200_raises_api_error(session, client):
    session.add("GET", f"{BASE}/api/x", body="not json")
    with pytest.raises(McHarborApiError):
        await client._request("GET", "/api/x")


async def test_202_approval_required_raises_hold(session, client):
    session.add(
        "POST",
        f"{BASE}/api/stacks/media/stop",
        status=202,
        payload={
            "success": False,
            "code": "err.forbidden",
            "data": {
                "reason": "approval_required",
                "approvalId": "ap1",
                "category": "stacks",
                "requiredApprovers": 1,
                "expiresAt": "2026-12-05T21:00:00Z",
            },
        },
    )
    with pytest.raises(McHarborApprovalRequired) as e:
        await client._request("POST", "/api/stacks/media/stop")
    assert e.value.hold.approval_id == "ap1"
    assert e.value.hold.required_approvers == 1


async def test_202_other_is_plain_success(session, client):
    session.add("POST", f"{BASE}/api/x", status=202, payload={"success": True, "data": {"q": 1}})
    assert await client._request("POST", "/api/x") == {"q": 1}


async def test_timeout_raises_connection_error(session, client):
    session.add("GET", f"{BASE}/api/x", exc=TimeoutError())
    with pytest.raises(McHarborConnectionError):
        await client._request("GET", "/api/x")


async def test_client_error_raises_connection_error(session, client):
    session.add("GET", f"{BASE}/api/x", exc=aiohttp.ClientConnectionError("down"))
    with pytest.raises(McHarborConnectionError):
        await client._request("GET", "/api/x")


def test_error_hierarchy():
    for cls in (
        McHarborConnectionError,
        McHarborAuthError,
        McHarborPermissionError,
        McHarborApiError,
        McHarborApprovalRequired,
    ):
        assert issubclass(cls, McHarborError)


async def test_key_never_in_exception_text(session, client, caplog):
    caplog.set_level("DEBUG")
    session.add("GET", f"{BASE}/api/a", status=401, payload={"success": False})
    session.add("GET", f"{BASE}/api/b", status=500, payload={"success": False, "code": "err.x"})
    session.add("GET", f"{BASE}/api/c", exc=aiohttp.ClientConnectionError(f"fail {KEY}"))
    session.add("GET", f"{BASE}/api/d", status=403, payload={"success": False})
    for path in ("/api/a", "/api/b", "/api/c", "/api/d"):
        with pytest.raises(McHarborError) as e:
            await client._request("GET", path)
        assert KEY not in str(e.value)
        assert KEY not in repr(e.value)
        assert e.value.__cause__ is None
    assert KEY not in repr(client)
    assert KEY not in str(client)
    assert KEY not in caplog.text
    assert repr(client) == "McHarborClient(base_url='https://mch.lan')"


async def test_path_segments_are_quoted(session, client):
    path = client._path("stacks", "my stack.v2", "stop")
    assert path == "/api/stacks/my%20stack.v2/stop"
    session.add("POST", f"{BASE}/api/stacks/my%20stack.v2/stop", payload={"success": True})
    await client._request("POST", path)
    assert session.calls[0]["url"] == f"{BASE}/api/stacks/my%20stack.v2/stop"


def test_quote_does_not_allow_slash_traversal(client):
    assert client._path("stacks", "a/b", "stop") == "/api/stacks/a%2Fb/stop"
