"""Tests for the API client core, run against a real local aiohttp server.

The server fixtures live in conftest.py.
"""

from __future__ import annotations

import asyncio
import json as jsonlib

import pytest
from aiohttp import web

from custom_components.mcharbor.api import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborAuthError,
    McHarborCertificateError,
    McHarborClient,
    McHarborConnectionError,
    McHarborError,
    McHarborPermissionError,
    normalize_url,
)
from custom_components.mcharbor.api.models import About

from .conftest import API_KEY, USER_AGENT


def test_normalize_url_strips_slash_and_api():
    assert normalize_url(" https://mch.lan/ ") == "https://mch.lan"
    assert normalize_url("https://mch.lan:8443/api/") == "https://mch.lan:8443"
    assert normalize_url("http://mch.lan/api") == "http://mch.lan"


@pytest.mark.parametrize("bad", ["mch.lan:8080", "ftp://mch.lan", "https://", "", "   "])
def test_normalize_url_requires_scheme_and_host(bad):
    with pytest.raises(ValueError):
        normalize_url(bad)


@pytest.mark.parametrize(
    "bad",
    [
        "https://user:hunter2@mch.lan",
        "https://user@mch.lan",
        "http://:hunter2@mch.lan:8080/api",
    ],
)
def test_normalize_url_rejects_userinfo_without_echoing_it(bad):
    with pytest.raises(ValueError) as exc:
        normalize_url(bad)
    assert "hunter2" not in str(exc.value)


@pytest.mark.parametrize("bad", ["https://mch.lan?x=1", "https://mch.lan/api#frag"])
def test_normalize_url_rejects_query_and_fragment(bad):
    with pytest.raises(ValueError):
        normalize_url(bad)


def test_client_with_credentials_in_url_is_never_built(http_session):
    with pytest.raises(ValueError) as exc:
        McHarborClient(http_session, "https://u:hunter2@mch.lan", API_KEY, user_agent=USER_AGENT)
    assert "hunter2" not in repr(exc.value)


def test_repr_never_contains_url_password(http_session):
    c = McHarborClient(http_session, "https://mch.lan:8443", API_KEY, user_agent=USER_AGENT)
    assert repr(c) == "McHarborClient(base_url='https://mch.lan:8443')"


async def test_request_sends_auth_and_user_agent(mch_state, client):
    mch_state.reply("GET", "/api/about", payload={"success": True, "data": {}})
    await client._request("GET", "/api/about")
    (seen,) = mch_state.seen
    assert seen.headers["Authorization"] == f"Bearer {API_KEY}"
    assert seen.headers["User-Agent"] == USER_AGENT


async def test_verify_ssl_false_still_connects(mch_state, http_session, mch_url):
    mch_state.reply("GET", "/api/about", payload={"success": True, "data": {"v": 1}})
    c = McHarborClient(http_session, mch_url, API_KEY, verify_ssl=False, user_agent="ua")
    assert await c._request("GET", "/api/about") == {"v": 1}


async def test_envelope_returns_data(mch_state, client):
    mch_state.reply(
        "GET", "/api/about", payload={"success": True, "data": {"version": "2026.12.1"}}
    )
    data = await client._request("GET", "/api/about")
    assert About.from_api(data) == About("2026.12.1")


async def test_query_params_and_json_body(mch_state, client):
    mch_state.reply("POST", "/api/x", payload={"success": True, "data": {"ok": 1}})
    assert await client._request("POST", "/api/x", params={"a": "1"}, json={"b": 2}) == {"ok": 1}
    (seen,) = mch_state.seen
    assert seen.query == {"a": "1"}
    assert jsonlib.loads(seen.body) == {"b": 2}


async def test_204_returns_none(mch_state, client):
    mch_state.reply("DELETE", "/api/x", status=204)
    assert await client._request("DELETE", "/api/x") is None


async def test_401_raises_auth_error(mch_state, client):
    mch_state.reply("GET", "/api/x", status=401, payload={"success": False})
    with pytest.raises(McHarborAuthError):
        await client._request("GET", "/api/x")


async def test_403_raises_permission_error_with_name(mch_state, client):
    mch_state.reply(
        "GET",
        "/api/x",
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


async def test_403_without_permission_name(mch_state, client):
    # The real McHarbor 403 body carries only a code and a translated message.
    mch_state.reply(
        "GET",
        "/api/x",
        status=403,
        payload={"success": False, "code": "err.rbac.permission_denied"},
    )
    with pytest.raises(McHarborPermissionError) as e:
        await client._request("GET", "/api/x")
    assert e.value.permission is None
    assert e.value.reason is None


async def test_403_carries_the_machine_reason(mch_state, client):
    mch_state.reply(
        "GET",
        "/api/x",
        status=403,
        payload={
            "success": False,
            "code": "err.forbidden",
            "data": {"reason": "separation_of_duties"},
        },
    )
    with pytest.raises(McHarborPermissionError) as e:
        await client._request("GET", "/api/x")
    assert e.value.reason == "separation_of_duties"


async def test_403_ignores_an_unsafe_reason(mch_state, client):
    mch_state.reply(
        "GET",
        "/api/x",
        status=403,
        payload={"success": False, "data": {"reason": "Not a reason! <b>x</b>"}},
    )
    with pytest.raises(McHarborPermissionError) as e:
        await client._request("GET", "/api/x")
    assert e.value.reason is None


async def test_409_carries_the_machine_reason(mch_state, client):
    mch_state.reply(
        "GET",
        "/api/x",
        status=409,
        payload={"success": False, "code": "err.forbidden", "data": {"reason": "not_pending"}},
    )
    with pytest.raises(McHarborApiError) as e:
        await client._request("GET", "/api/x")
    assert e.value.reason == "not_pending"


async def test_500_raises_api_error_with_code(mch_state, client):
    mch_state.reply(
        "GET",
        "/api/x",
        status=500,
        payload={"success": False, "error": "boom", "code": "err.internal"},
    )
    with pytest.raises(McHarborApiError) as e:
        await client._request("GET", "/api/x")
    assert e.value.status == 500
    assert e.value.code == "err.internal"


async def test_non_json_error_body(mch_state, client):
    mch_state.reply("GET", "/api/x", status=502, body="<html>bad gateway</html>")
    with pytest.raises(McHarborApiError) as e:
        await client._request("GET", "/api/x")
    assert e.value.status == 502
    assert e.value.code is None


async def test_success_false_on_200_raises_api_error(mch_state, client):
    mch_state.reply("GET", "/api/x", payload={"success": False, "code": "err.bad"})
    with pytest.raises(McHarborApiError) as e:
        await client._request("GET", "/api/x")
    assert e.value.code == "err.bad"


async def test_invalid_json_on_200_raises_api_error(mch_state, client):
    mch_state.reply("GET", "/api/x", body="not json")
    with pytest.raises(McHarborApiError):
        await client._request("GET", "/api/x")


async def test_202_approval_required_raises_hold(mch_state, client):
    mch_state.reply(
        "POST",
        "/api/stacks/media/stop",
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


async def test_202_approval_required_with_bad_approver_count(mch_state, client):
    mch_state.reply(
        "POST",
        "/api/x",
        status=202,
        payload={
            "success": False,
            "data": {"reason": "approval_required", "approvalId": "a", "requiredApprovers": "x"},
        },
    )
    with pytest.raises(McHarborApprovalRequired) as e:
        await client._request("POST", "/api/x")
    assert e.value.hold.required_approvers == 0


async def test_202_other_is_plain_success(mch_state, client):
    mch_state.reply("POST", "/api/x", status=202, payload={"success": True, "data": {"q": 1}})
    assert await client._request("POST", "/api/x") == {"q": 1}


async def test_timeout_raises_connection_error(mch_state, client):
    async def slow(request: web.Request) -> web.StreamResponse:
        await asyncio.sleep(5)
        return web.json_response({"success": True, "data": {}})

    mch_state.on("GET", "/api/slow", slow)
    with pytest.raises(McHarborConnectionError):
        await client._request("GET", "/api/slow", timeout=0.2)


async def test_refused_connection_raises_connection_error(http_session, unused_port_url):
    c = McHarborClient(http_session, unused_port_url, API_KEY, user_agent="ua")
    with pytest.raises(McHarborConnectionError):
        await c._request("GET", "/api/about")


async def test_oversized_body_with_content_length_is_a_connection_error(mch_state, client):
    big = b'{"success":true,"data":"' + b"x" * (8 * 1024 * 1024) + b'"}'
    mch_state.reply("GET", "/api/big", body=big.decode())
    with pytest.raises(McHarborConnectionError) as exc:
        await client._request("GET", "/api/big")
    assert API_KEY not in str(exc.value)


async def test_endless_chunked_body_is_cut_at_the_cap(mch_state, client):
    sent = 0

    async def endless(request: web.Request) -> web.StreamResponse:
        nonlocal sent
        resp = web.StreamResponse()  # chunked: no Content-Length
        await resp.prepare(request)
        try:
            for _ in range(2000):  # up to 128 MiB if nobody stops us
                await resp.write(b"x" * 65_536)
                sent += 65_536
        except (ConnectionResetError, ConnectionError):
            pass
        return resp

    mch_state.on("GET", "/api/endless", endless)
    with pytest.raises(McHarborConnectionError):
        await client._request("GET", "/api/endless", timeout=30)
    assert sent < 64 * 1024 * 1024


async def test_body_under_the_cap_is_read_whole(mch_state, client):
    payload = "y" * (2 * 1024 * 1024)
    mch_state.reply("GET", "/api/ok", payload={"success": True, "data": payload})
    assert await client._request("GET", "/api/ok") == payload


def test_error_hierarchy():
    for cls in (
        McHarborConnectionError,
        McHarborAuthError,
        McHarborPermissionError,
        McHarborApiError,
        McHarborApprovalRequired,
    ):
        assert issubclass(cls, McHarborError)


async def test_key_never_leaks(mch_state, client, http_session, unused_port_url, caplog):
    caplog.set_level("DEBUG")
    mch_state.reply("GET", "/api/a", status=401, payload={"success": False})
    mch_state.reply("GET", "/api/b", status=500, payload={"success": False, "code": "err.x"})
    mch_state.reply("GET", "/api/d", status=403, payload={"success": False})
    errors: list[McHarborError] = []
    for path in ("/api/a", "/api/b", "/api/d"):
        with pytest.raises(McHarborError) as e:
            await client._request("GET", path)
        errors.append(e.value)
    refused = McHarborClient(http_session, unused_port_url, API_KEY, user_agent="ua")
    with pytest.raises(McHarborConnectionError) as e:
        await refused._request("GET", "/api/c")
    errors.append(e.value)
    for err in errors:
        assert API_KEY not in str(err)
        assert API_KEY not in repr(err)
        assert err.__cause__ is None
    for c in (client, refused):
        assert API_KEY not in repr(c)
        assert API_KEY not in str(c)
    assert API_KEY not in caplog.text
    assert repr(client).startswith("McHarborClient(base_url='http://127.0.0.1:")


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("my stack.v2", "/api/stacks/my%20stack.v2/stop"),
        ("a/b", "/api/stacks/a%2Fb/stop"),
    ],
)
async def test_path_segments_are_quoted(mch_state, client, name, raw):
    path = client._path("stacks", name, "stop")
    assert path == raw
    mch_state.reply("POST", raw, payload={"success": True, "data": None})
    await client._request("POST", path)
    (seen,) = mch_state.seen
    assert seen.raw_path == raw


async def test_client_sends_integration_user_agent_with_manifest_version(
    mch_state, http_session, mch_url
):
    import json
    from pathlib import Path

    from custom_components.mcharbor.const import USER_AGENT as INTEGRATION_UA

    manifest = Path(__file__).parents[2] / "custom_components" / "mcharbor" / "manifest.json"
    version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    assert INTEGRATION_UA == f"HomeAssistant-McHarbor/{version}"

    c = McHarborClient(http_session, mch_url, API_KEY, user_agent=INTEGRATION_UA)
    mch_state.reply("GET", "/api/about", payload={"success": True, "data": {}})
    await c._request("GET", "/api/about")
    (seen,) = mch_state.seen
    assert seen.headers["User-Agent"] == INTEGRATION_UA


def test_transport_error_names_certificate_and_os_reason():
    import ssl

    from aiohttp import ClientConnectorCertificateError, ClientConnectorError
    from aiohttp.client_reqrep import ConnectionKey

    key = ConnectionKey("h", 8705, True, False, None, None, None)
    cert = ClientConnectorCertificateError(key, ssl.SSLCertVerificationError("self-signed"))
    assert isinstance(McHarborClient._transport_error(cert), McHarborCertificateError)

    refused = ClientConnectorError(key, ConnectionRefusedError(111, "Connection refused"))
    err = McHarborClient._transport_error(refused)
    assert type(err) is McHarborConnectionError
    assert err.reason == "ClientConnectorError: Connection refused"
