"""Stack status rule (no Home Assistant imports)."""

from __future__ import annotations

from collections.abc import Iterable

COMPOSE_PROJECT_LABEL = "com.docker.compose.project"


def derive_stack_status(container_states: Iterable[str]) -> str:
    """Return running, partial or stopped.

    Mirrors McHarbor modules/stacks/service.go deriveStatus: a state counts as
    running when, lower-cased, it is "running" or "up"; no containers is stopped.
    """
    total = 0
    running = 0
    for state in container_states:
        total += 1
        if state.lower() in ("running", "up"):
            running += 1
    if total == 0 or running == 0:
        return "stopped"
    return "running" if running == total else "partial"
