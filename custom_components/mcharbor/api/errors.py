"""Exceptions raised by the McHarbor API client.

None of these ever carry the API key in their text.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import ApprovalHold


class McHarborError(Exception):
    """Base class for all McHarbor client errors."""


class McHarborConnectionError(McHarborError):
    """Network, timeout or TLS failure."""

    def __init__(self, message: str = "cannot connect", reason: str | None = None) -> None:
        super().__init__(message)
        # Set only by the client from exception class names and OS error text, so safe to log.
        self.reason = reason


class McHarborCertificateError(McHarborConnectionError):
    """The server's TLS certificate could not be verified (self-signed, expired, wrong name)."""


class McHarborAuthError(McHarborError):
    """HTTP 401: the API key was rejected."""


class McHarborPermissionError(McHarborError):
    """HTTP 403: the key lacks a permission."""

    def __init__(
        self,
        message: str = "permission denied",
        permission: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.permission = permission
        # McHarbor's machine reason (`data.reason`, for example "separation_of_duties"); only
        # a short lowercase word, so safe to log and to compare.
        self.reason = reason


class McHarborApiError(McHarborError):
    """Any other non-success answer."""

    def __init__(
        self, message: str, status: int, code: str | None = None, reason: str | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.reason = reason  # as on McHarborPermissionError


class McHarborApprovalRequired(McHarborError):  # noqa: N818 - public name fixed by the contract
    """HTTP 202: the call was held for approval."""

    def __init__(self, hold: ApprovalHold) -> None:
        super().__init__(f"approval required ({hold.approval_id})")
        self.hold = hold
