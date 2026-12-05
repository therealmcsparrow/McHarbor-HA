"""McHarbor API client (no Home Assistant imports)."""

from .client import McHarborClient, normalize_url
from .errors import (
    McHarborApiError,
    McHarborApprovalRequired,
    McHarborAuthError,
    McHarborConnectionError,
    McHarborError,
    McHarborPermissionError,
)

__all__ = [
    "McHarborApiError",
    "McHarborApprovalRequired",
    "McHarborAuthError",
    "McHarborClient",
    "McHarborConnectionError",
    "McHarborError",
    "McHarborPermissionError",
    "normalize_url",
]
