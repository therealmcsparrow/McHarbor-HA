"""Approval tracking (stub; Task 12 replaces the body)."""

from __future__ import annotations

from typing import Any


class ApprovalTracker:
    """Placeholder with loose signatures so later tasks can fill in the real ones."""

    def __init__(self) -> None:
        self.tracked: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def track(self, *args: Any, **kwargs: Any) -> None:
        self.tracked.append((args, kwargs))

    def resume(self, *args: Any, **kwargs: Any) -> None:
        """Nothing to resume yet."""

    def stop(self, *args: Any, **kwargs: Any) -> None:
        """Nothing to stop yet."""

    def pending_for(self, *args: Any, **kwargs: Any) -> None:
        return None
