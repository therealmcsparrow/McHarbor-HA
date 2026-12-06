"""Shared test fixtures."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.mcharbor.api.models import About, Environment, Health, Permissions

NARROW_PERMS = Permissions(
    permissions=frozenset(
        {"environments.view", "containers.view", "stacks.view", "events.view"}
    ),
    wildcard=False,
    environments={},
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading of custom integrations in every test."""
    yield


@pytest.fixture
def mock_client():
    """Patch McHarborClient where config_flow imports it; tweak .client.<method> per test."""
    client = MagicMock()
    client.get_about = AsyncMock(return_value=About(version="2026.11.2"))
    client.get_health = AsyncMock(return_value=Health(instance_id="inst-1"))
    client.get_permissions = AsyncMock(return_value=NARROW_PERMS)
    client.get_license_tier = AsyncMock(return_value="commercial")
    client.get_environments = AsyncMock(
        return_value=[
            Environment(id="1", name="Local", is_active=True, agent_status=None),
            Environment(id="2", name="Edge", is_active=True, agent_status="connected"),
        ]
    )
    with patch("custom_components.mcharbor.config_flow.McHarborClient", return_value=client) as cls:
        yield SimpleNamespace(client=client, cls=cls)
