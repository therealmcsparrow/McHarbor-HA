"""SSE parser tests plus McHarborClient.stream_events against a real local server."""

from __future__ import annotations

import json as jsonlib
from collections.abc import AsyncIterator

import pytest
from aiohttp import web

from custom_components.mcharbor.api import (
    McHarborApiError,
    McHarborAuthError,
    McHarborConnectionError,
)
from custom_components.mcharbor.api.sse import SseEvent, SseFrameTooLarge, parse_sse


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


# ---- size caps (M5-M1) --------------------------------------------------

MIB = 1024 * 1024


async def test_parse_sse_endless_frame_stops_before_the_buffer_grows():
    """A frame that never ends is dropped once it passes 1 MiB; no more input is read."""
    pulled = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal pulled
        yield b"event: container\n"
        while True:
            pulled += 1
            yield b"data: " + b"x" * 10_000 + b"\n"

    with pytest.raises(SseFrameTooLarge):
        async for _ in parse_sse(endless()):
            pass
    assert pulled <= MIB // 10_000 + 2


async def test_parse_sse_single_oversized_line_raises():
    async def one() -> AsyncIterator[bytes]:
        yield b"data: " + b"x" * (MIB + 1) + b"\n"

    with pytest.raises(SseFrameTooLarge):
        async for _ in parse_sse(one()):
            pass


async def test_parse_sse_cap_is_per_frame_not_per_stream():
    frame = 'data: {"a":"' + "y" * 600_000 + '"}\n\n'
    events = await collect(frame * 5)  # 3 MB in total, each frame under the cap
    assert len(events) == 5


async def test_parse_sse_comment_and_event_lines_do_not_accumulate():
    text = (": c\n" + "event: a\n") * 100_000 + 'data: {"n":1}\n\n'
    assert [e.data for e in await collect(text)] == [{"n": 1}]


async def test_stream_events_oversized_frame_is_a_connection_error(client, mch_state):
    async def handler(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        await resp.write(b'event: connected\ndata: {"status":"connected"}\n\n')
        try:
            await resp.write(b"event: container\n")
            for _ in range(200):  # 200 x 64 KiB, no blank line
                await resp.write(b"data: " + b"x" * 65_000 + b"\n")
        except ConnectionResetError:
            pass
        return resp

    mch_state.on("GET", "/api/events/stream", handler)
    seen = []
    with pytest.raises(McHarborConnectionError) as exc:
        async for event in client.stream_events("e1"):
            seen.append(event.event)
    assert seen == ["connected"]
    assert "mch_secret" not in str(exc.value)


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
