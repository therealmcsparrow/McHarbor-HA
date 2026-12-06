"""Size caps of the api package. A hostile or broken server must not grow memory without bound."""

from __future__ import annotations

# One SSE line or frame, and everything buffered for one pending frame.
MAX_SSE_FRAME_BYTES = 1024 * 1024
# One REST response body.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
