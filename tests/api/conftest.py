"""Shared fixtures for API client tests: a real local aiohttp server."""

from __future__ import annotations

import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.mcharbor.api import McHarborClient

API_KEY = "mch_secret"
USER_AGENT = "HomeAssistant-McHarbor/test"


@dataclass
class Seen:
    """What the server received for one request."""

    method: str
    raw_path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes


@dataclass
class ServerState:
    """Scripted answers (by method and raw path) and the requests received."""

    routes: dict[tuple[str, str], Any] = field(default_factory=dict)
    seen: list[Seen] = field(default_factory=list)

    def on(self, method: str, raw_path: str, handler: Any) -> None:
        """Register an aiohttp handler for an exact method and raw (encoded) path."""
        self.routes[(method.upper(), raw_path)] = handler

    def reply(
        self,
        method: str,
        raw_path: str,
        *,
        status: int = 200,
        payload: Any = None,
        body: str | None = None,
    ) -> None:
        async def handler(request: web.Request) -> web.StreamResponse:
            if body is not None:
                return web.Response(status=status, text=body)
            if payload is None:
                return web.Response(status=status)
            return web.json_response(payload, status=status)

        self.on(method, raw_path, handler)


@pytest.fixture
async def mch_state() -> ServerState:
    return ServerState()


@pytest.fixture
async def mch_server(mch_state: ServerState, socket_enabled: None) -> AsyncIterator[TestServer]:
    async def dispatch(request: web.Request) -> web.StreamResponse:
        mch_state.seen.append(
            Seen(
                method=request.method,
                raw_path=request.raw_path.split("?", 1)[0],
                query=dict(request.query),
                headers=dict(request.headers),
                body=await request.read(),
            )
        )
        handler = mch_state.routes.get((request.method, request.raw_path.split("?", 1)[0]))
        if handler is None:
            return web.json_response({"success": False, "code": "err.not_found"}, status=404)
        return await handler(request)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", dispatch)
    server = TestServer(app)
    await server.start_server()
    try:
        yield server
    finally:
        await server.close()


@pytest.fixture
async def http_session(socket_enabled: None) -> AsyncIterator[aiohttp.ClientSession]:
    async with aiohttp.ClientSession() as session:
        yield session


@pytest.fixture
def mch_url(mch_server: TestServer) -> str:
    return str(mch_server.make_url("")).rstrip("/")


@pytest.fixture
def client(http_session: aiohttp.ClientSession, mch_url: str) -> McHarborClient:
    return McHarborClient(http_session, mch_url, API_KEY, user_agent=USER_AGENT)


@pytest.fixture
def unused_port_url(socket_enabled: None) -> str:
    """A URL on a port nothing listens on (connection refused)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}"
