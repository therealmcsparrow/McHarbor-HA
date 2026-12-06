"""Server-Sent Events parser (no Home Assistant imports)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from .limits import MAX_SSE_FRAME_BYTES

DEFAULT_EVENT = "message"


class SseFrameTooLarge(ValueError):
    """One line or one pending frame is over the size cap; the stream must be dropped."""


@dataclass(frozen=True)
class SseEvent:
    """One dispatched frame whose data was a JSON object."""

    event: str
    data: dict[str, Any]


async def parse_sse(
    lines: AsyncIterator[bytes], max_bytes: int = MAX_SSE_FRAME_BYTES
) -> AsyncIterator[SseEvent]:
    """Yield events from raw SSE lines.

    A blank line dispatches the frame. Lines starting with ':' are comments.
    Frames whose data is not a JSON object are skipped. A frame still open
    when the input ends is dropped, as the SSE spec says.

    A line, or the data buffered for one frame, over `max_bytes` raises
    SseFrameTooLarge before anything more is read or kept.
    """
    event = DEFAULT_EVENT
    data: list[str] = []
    buffered = 0
    async for raw in lines:
        if len(raw) > max_bytes:
            raise SseFrameTooLarge("SSE line over the size cap")
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            parsed = _dispatch(event, data)
            event, data, buffered = DEFAULT_EVENT, [], 0
            if parsed is not None:
                yield parsed
            continue
        if line.startswith(":"):
            continue
        field, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value or DEFAULT_EVENT
        elif field == "data":
            buffered += len(raw)
            if buffered > max_bytes:
                raise SseFrameTooLarge("SSE frame over the size cap")
            data.append(value)


def _dispatch(event: str, data: list[str]) -> SseEvent | None:
    if not data:
        return None
    try:
        decoded = json.loads("\n".join(data))
    except ValueError:
        return None
    if not isinstance(decoded, dict):
        return None
    return SseEvent(event, decoded)
