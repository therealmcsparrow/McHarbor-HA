"""McHarbor API client (no Home Assistant imports)."""

from .client import McHarborClient, normalize_url
from .errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborAuthError,
    McHarborCertificateError,
    McHarborConnectionError,
    McHarborError,
    McHarborPermissionError,
)
from .sse import SseEvent, parse_sse
from .status import COMPOSE_PROJECT_LABEL, derive_stack_status

__all__ = [
    "COMPOSE_PROJECT_LABEL",
    "SseEvent",
    "derive_stack_status",
    "parse_sse",
    "McHarborApiError",
    "McHarborApprovalRequired",
    "McHarborAuthError",
    "McHarborCertificateError",
    "McHarborClient",
    "McHarborConnectionError",
    "McHarborError",
    "McHarborPermissionError",
    "normalize_url",
]
