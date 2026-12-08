"""Tests for API models."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from custom_components.mcharbor.api.models import (
    About,
    AlertEvent,
    Approval,
    ApprovalHold,
    Container,
    ContainerStats,
    Environment,
    Health,
    Permissions,
    Stack,
    UpdateInfo,
    is_transient_name,
    parse_version,
)

FIXTURES = Path(__file__).parent.parent / "fixtures"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_container_name_strips_slash():
    c = Container.from_api(load("containers.json")[0])
    assert c.name == "plex"
    assert c.id == "c1"
    assert c.stack_name == "media"
    assert c.protected is False


def test_container_null_labels_and_protected():
    c = Container.from_api(load("containers.json")[1])
    assert c.labels == {}
    assert c.stack_name is None
    assert c.protected is True
    assert c.health is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("Up 2 hours (healthy)", "healthy"),
        ("Up 2 hours (unhealthy)", "unhealthy"),
        ("Up 5 seconds (health: starting)", "starting"),
        ("Up 3 min", None),
        ("", None),
    ],
)
def test_container_health_parsing(status, expected):
    c = Container.from_api({"Id": "x", "Names": ["/x"], "Status": status})
    assert c.health == expected


def test_container_without_names():
    assert Container.from_api({"Id": "abc"}).name == "abc"


def test_permissions_has():
    wild = Permissions.from_api({"permissions": [], "wildcard": True})
    assert wild.has("anything.at.all") is True

    p = Permissions.from_api(
        {
            "permissions": ["containers.view"],
            "wildcard": False,
            "environments": {"env1": ["stacks.manage"]},
        }
    )
    assert p.has("containers.view") is True
    assert p.has("containers.view", "env2") is True
    assert p.has("stacks.manage") is False
    assert p.has("stacks.manage", "env1") is True
    assert p.has("stacks.manage", "env2") is False


def test_permissions_missing_environments():
    p = Permissions.from_api({"permissions": ["a"], "wildcard": False})
    assert p.environments == {}


def test_parse_version():
    assert parse_version("2026.12.1") == (2026, 12, 1)
    assert parse_version("v2026.12.1") == (2026, 12, 1)
    assert parse_version("2026.12.1-rc1") == (2026, 12, 1)
    assert parse_version("2026.12") is None
    assert parse_version("dev") is None
    assert parse_version("") is None


def test_about_health():
    assert About.from_api({"version": "2026.12.1"}).version == "2026.12.1"
    assert Health.from_api({"status": "ok", "instanceId": "i1"}).instance_id == "i1"


def test_environment_connected():
    e = Environment.from_api({"id": "e", "name": "n", "isActive": True, "agentStatus": None})
    assert e.connected is True
    e = Environment.from_api(
        {"id": "e", "name": "n", "isActive": True, "agentStatus": "disconnected"}
    )
    assert e.connected is False
    e = Environment.from_api({"id": "e", "name": "n", "isActive": False})
    assert e.connected is False


def test_container_stats():
    s = ContainerStats.from_api({"id": "c1", "cpuPercent": 1.5, "memPercent": 20})
    assert (s.id, s.cpu_percent, s.mem_percent) == ("c1", 1.5, 20.0)


def test_stack_from_fixture():
    s = Stack.from_api(load("stacks.json")[0])
    assert s.name == "media"
    assert s.environment_id == "env1"
    assert len(s.services) == 2
    assert s.services[0].container_id == "c1"
    assert s.services[1].container_id is None
    assert isinstance(s.services, tuple)


def test_stack_null_services():
    s = Stack.from_api({"id": "s", "name": "n", "services": None})
    assert s.services == ()


def test_alert_event():
    a = AlertEvent.from_api(
        {
            "id": "ev1",
            "alertId": "a1",
            "alertName": "CPU",
            "subjectName": "plex",
            "state": "firing",
            "severity": "critical",
            "message": "m",
            "createdAt": "2026-12-05T20:00:00Z",
        }
    )
    assert a.alert_name == "CPU"
    assert a.environment_id is None


def test_approval():
    a = Approval.from_api(load("approval.json"))
    assert a.id == "ap1"
    assert a.environment_id == "env1"
    assert a.resource_name == "media"
    assert a.expires_at == datetime(2026, 12, 5, 21, 0, tzinfo=UTC)
    assert a.result_status == 200


def test_approval_bad_expiry_and_null_result():
    a = Approval.from_api({"id": "x", "expiresAt": "garbage", "resultStatus": None})
    assert a.expires_at is None
    assert a.result_status is None


def test_approval_hold():
    h = ApprovalHold.from_api(
        {
            "reason": "approval_required",
            "approvalId": "ap1",
            "category": "stacks",
            "requiredApprovers": 2,
            "expiresAt": "2026-12-05T21:00:00Z",
        }
    )
    assert h.approval_id == "ap1"
    assert h.required_approvers == 2
    assert h.expires_at is not None


@pytest.mark.parametrize("bad", ["x", None, [], {}, True, float("inf"), ""])
def test_approval_hold_bad_required_approvers_becomes_zero(bad):
    h = ApprovalHold.from_api({"approvalId": "a", "requiredApprovers": bad})
    assert h.required_approvers == 0


def test_update_info():
    u = UpdateInfo.from_api(
        {"updateAvailable": True, "currentVersion": "1", "latestVersion": "2"}
    )
    assert (u.update_available, u.current, u.remote) == (True, "1", "2")
    u = UpdateInfo.from_api({})
    assert u.update_available is False and u.current is None


def test_update_info_reads_digest_fields_from_mcharbor():
    u = UpdateInfo.from_api(
        {"updateAvailable": True, "currentDigest": "sha256:a", "remoteDigest": "sha256:b"}
    )
    assert (u.update_available, u.current, u.remote) == (True, "sha256:a", "sha256:b")


def test_update_info_keeps_error():
    u = UpdateInfo.from_api({"updateAvailable": False, "error": "registry rate limit"})
    assert u.error == "registry rate limit"
    assert UpdateInfo.from_api({"updateAvailable": False, "error": ""}).error is None
    assert UpdateInfo.from_api({}).error is None


def test_update_info_stack_error_from_top_level_or_first_failed_service():
    top = UpdateInfo.from_api({"error": "boom", "services": [{"error": "svc"}]})
    assert top.error == "boom"
    svc = UpdateInfo.from_api({"services": ["junk", {"error": ""}, {"error": "svc"}]})
    assert svc.error == "svc"
    assert UpdateInfo.from_api({"services": None}).error is None


# ---- transient recreate names ------------------------------------------------

FULL_ID = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    ("name", "cid"),
    [
        ("plex-old-1765195200", ""),  # McHarbor: old container during recreate
        ("mcharbor-recreate-0123456789ab-d4mq2", ""),  # McHarbor: replacement before rename
        ("0123456789ab_plex", FULL_ID),  # Docker Compose: old container during recreate
    ],
)
def test_transient_recreate_names(name, cid):
    assert is_transient_name(name, cid)


@pytest.mark.parametrize(
    ("name", "cid"),
    [
        ("plex", FULL_ID),
        ("old-backup", ""),
        ("plex-old", ""),
        ("plex-old-12", ""),  # too short to be a unix time
        ("0123456789ab_plex", ""),  # no id to compare with
        ("fedcba987654_plex", FULL_ID),  # prefix is not this container's id
    ],
)
def test_regular_names_are_not_transient(name, cid):
    assert not is_transient_name(name, cid)
