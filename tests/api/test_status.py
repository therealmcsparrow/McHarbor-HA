"""Stack status rule, mirroring McHarbor modules/stacks/service.go deriveStatus."""

from __future__ import annotations

import pytest

from custom_components.mcharbor.api.status import COMPOSE_PROJECT_LABEL, derive_stack_status


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (["running", "running"], "running"),
        (["running", "exited"], "partial"),
        (["exited"], "stopped"),
        ([], "stopped"),
        (["Running", "UP"], "running"),  # McHarbor lower-cases and also counts "up"
        (["up", "created"], "partial"),
        (["paused", "restarting"], "stopped"),
    ],
)
def test_derive_stack_status(states, expected):
    assert derive_stack_status(states) == expected


def test_derive_stack_status_accepts_generators():
    assert derive_stack_status(s for s in ["running", "dead"]) == "partial"


def test_compose_project_label():
    assert COMPOSE_PROJECT_LABEL == "com.docker.compose.project"
