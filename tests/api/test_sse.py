"""SSE parser tests plus McHarborClient.stream_events against a real local server."""

from __future__ import annotations

import json as jsonlib
from collections.abc import AsyncIterator

import pytest
from aiohttp import web

from custom_components.mcharbor.api import McHarborApiError, McHarborAuthError
from custom_components.mcharbor.api.sse import SseEvent, parse_sse


async def lines(text: str) -> AsyncIterator[bytes]:
    for line in text.splitlines(keepends=True):
        yield line.encode()


async def collect(text: str) -> list[SseEvent]:
    return [e async for e in parse_sse(lines(text))]


CONTAINER = {
    "type": "container",
    "action": "stop",
    "actor": {"id": "abc", "attributes": {"name": "web", "com.docker.compose.project": "media"}},
    "time": 1700000000,
}


async def test_parse_sse_connected_then_container_event():
    text = (
        'event: connected\ndata: {"status":"connected"}\n\n'
        f"event: container\ndata: {jsonlib.dumps(CONTAINER)}\n\n"
    )
    events = await collect(text)
    assert events == [
        SseEvent("connected", {"status": "connected"}),
        SseEvent("container", CONTAINER),
    ]


async def test_parse_sse_multiline_data_and_comments():
    text = (
        ": a comment\n"
        "event: container\n"
        'data: {"type": "container",\n'
        'data:  "action": "start"}\n'
        ": another\n"
        "\n"
    )
    events = await collect(text)
    assert events == [SseEvent("container", {"type": "container", "action": "start"})]


async def test_parse_sse_handles_crlf_and_no_space_after_colon():
    async def crlf() -> AsyncIterator[bytes]:
        yield b"event:x\r\n"
        yield b'data:{"a":1}\r\n'
        yield b"\r\n"

    assert [e async for e in parse_sse(crlf())] == [SseEvent("x", {"a": 1})]


async def test_parse_sse_default_event_name_is_message():
    assert await collect('data: {"a":1}\n\n') == [SseEvent("message", {"a": 1})]


async def test_parse_sse_skips_malformed_json():
    text = (
        'event: container\ndata: {"n":1}\n\n'
        "event: container\ndata: {not json\n\n"
        "event: container\ndata: [1,2]\n\n"
        "event: container\ndata: \n\n"
        'event: container\ndata: {"n":2}\n\n'
    )
    events = await collect(text)
    assert [e.data["n"] for e in events] == [1, 2]


async def test_parse_sse_error_event_passes_through():
    events = await collect('event: error\ndata: {"error":"event stream error"}\n\n')
    assert events == [SseEvent("error", {"error": "event stream error"})]


async def test_parse_sse_drops_unterminated_final_frame():
    # A frame is only dispatched by a blank line; a cut-off tail is discarded.
    events = await collect('event: a\ndata: {"n":1}\n\nevent: b\ndata: {"n":2}\n')
    assert [e.event for e in events] == ["a"]


async def test_parse_sse_event_name_does_not_leak_between_frames():
    events = await collect('event: a\ndata: {"n":1}\n\ndata: {"n":2}\n\n')
    assert [e.event for e in events] == ["a", "message"]


# ---- stream_events against the real server -----------------------------


async def test_stream_events_yields_events_and_ends_when_server_closes(client, mch_state):
    async def handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        await resp.write(b'event: connected\ndata: {"status":"connected"}\n\n')
        await resp.write(b"event: container\ndata: {broken\n\n")
        await resp.write(f"event: container\ndata: {jsonlib.dumps(CONTAINER)}\n\n".encode())
        await resp.write_eof()
        return resp

    mch_state.on("GET", "/api/events/stream", handler)
    events = [e async for e in client.stream_events("env 1")]
    assert events == [
        SseEvent("connected", {"status": "connected"}),
        SseEvent("container", CONTAINER),
    ]
    seen = mch_state.seen[-1]
    assert seen.query == {"env": "env 1"}
    assert seen.headers["Authorization"] == "Bearer mch_secret"
    assert seen.headers["Accept"] == "text/event-stream"


async def test_stream_events_401_raises_auth_error(client, mch_state):
    mch_state.reply("GET", "/api/events/stream", status=401, payload={"success": False})
    with pytest.raises(McHarborAuthError) as exc:
        async for _ in client.stream_events("e1"):
            pass
    assert "mch_secret" not in str(exc.value)


async def test_stream_events_http_error_maps_like_request(client, mch_state):
    mch_state.reply(
        "GET",
        "/api/events/stream",
        status=500,
        payload={"success": False, "code": "err.events_failed"},
    )
    with pytest.raises(McHarborApiError) as exc:
        async for _ in client.stream_events("e1"):
            pass
    assert exc.value.status == 500
