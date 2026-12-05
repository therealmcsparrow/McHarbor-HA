"""Server-Sent Events parser (no Home Assistant imports)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

DEFAULT_EVENT = "message"


@dataclass(frozen=True)
class SseEvent:
    """One dispatched frame whose data was a JSON object."""

    event: str
    data: dict[str, Any]


async def parse_sse(lines: AsyncIterator[bytes]) -> AsyncIterator[SseEvent]:
    """Yield events from raw SSE lines.

    A blank line dispatches the frame. Lines starting with ':' are comments.
    Frames whose data is not a JSON object are skipped. A frame still open
    when the input ends is dropped, as the SSE spec says.
    """
    event = DEFAULT_EVENT
    data: list[str] = []
    async for raw in lines:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            parsed = _dispatch(event, data)
            event, data = DEFAULT_EVENT, []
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
