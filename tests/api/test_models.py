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
    HostDisk,
    HostInfo,
    Permissions,
    ServiceUpdate,
    Stack,
    UpdateInfo,
    is_transient_name,
    parse_version,
    recreated_name,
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


@pytest.mark.parametrize(
    "name",
    [
        "plex-old-1765195200",  # McHarbor: old container during recreate
        "mcharbor-recreate-0123456789ab-d4mq2",  # McHarbor: replacement before rename
        "0123456789ab_plex",  # Docker Compose v1: old container during recreate
        # Docker Compose v2: the replacement, named after the id of the one it replaces
        "fedcba987654_media-plex-1",
        "mcharbor-compose-helper-d4mq2abc",  # McHarbor self-update helper
        "mcharbor-compose-helper-d4mq2abc-watchdog",
        "mcharbor-agent-recreate-helper-1765195200123456789",
    ],
)
def test_transient_recreate_names(name):
    assert is_transient_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "plex",
        "old-backup",
        "plex-old",
        "plex-old-12",  # too short to be a unix time
        "0123456789a_plex",  # 11 characters, not a short id
        "0123456789xy_plex",  # not hex
        "0123456789ab-plex",  # no underscore
        "mcharbor-helper",
    ],
)
def test_regular_names_are_not_transient(name):
    assert not is_transient_name(name)


def _api(**kw):
    return {"Id": "ab" * 32, "Names": ["/plex"], "Image": "img", "State": "running", **kw}


def test_container_without_a_name_is_transient():
    """Docker can list a container that is being removed without any name."""
    c = Container.from_api(_api(Names=None))
    assert c.transient
    assert is_transient_name("ab" * 32)


def test_container_name_ignores_link_aliases():
    c = Container.from_api(_api(Names=["/other/plex-alias", "/plex"]))
    assert c.name == "plex"


@pytest.mark.parametrize(
    "labels",
    [
        {"com.mcharbor.helper": "host-command"},
        {"com.mcharbor.secret-volume": "seeder"},
        {"com.mcharbor.sbom-runner": "true"},
        {"com.docker.compose.oneoff": "True", "com.docker.compose.project": "media"},
    ],
)
def test_helper_containers_are_transient(labels):
    """McHarbor's helpers have no name of their own, so Docker gives them a random one."""
    assert Container.from_api(_api(Names=["/hungry_wozniak"], Labels=labels)).transient


def test_compose_service_is_not_transient():
    labels = {"com.docker.compose.oneoff": "False", "com.docker.compose.project": "media"}
    assert not Container.from_api(_api(Labels=labels)).transient


def test_stack_name_falls_back_to_compose_project():
    """McHarbor sends StackName only for containers linked to a stack by hand."""
    labels = {"com.docker.compose.project": "media"}
    assert Container.from_api(_api(Labels=labels)).stack_name == "media"
    assert Container.from_api(_api(Labels=labels, StackName="linked")).stack_name == "linked"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("plex-old-1765195200", "plex"),
        ("0123456789ab_media-plex-1", "media-plex-1"),
        ("mcharbor-recreate-0123456789ab-d4mq2", None),
        ("plex", None),
    ],
)
def test_recreated_name(name, expected):
    assert recreated_name(name) == expected


# ---- host ------------------------------------------------------------------


def test_host_info_from_api():
    info = HostInfo.from_api(
        {
            "ncpu": 8,
            "memTotal": 1000,
            "memUsed": 400,
            "memPercent": 40.0,
            "cpuPercent": 12.5,
            "load1": 0.5,
            "load5": 1,
            "load15": 1.5,
            "serverVersion": "27.3.1",
            "os": "Debian",
            "architecture": "x86_64",
            "kernelVersion": "6.1.0",
            "hostname": "nas",
            "uptime": 3600,
        }
    )
    assert info.cpus == 8 and info.mem_total == 1000 and info.mem_used == 400
    assert info.cpu_percent == 12.5 and info.load5 == 1.0
    assert info.docker_version == "27.3.1" and info.uptime == 3600


def test_host_info_bad_values_become_none():
    info = HostInfo.from_api(
        {"cpuPercent": "high", "load1": float("nan"), "ncpu": True, "hostname": "", "uptime": 1.5}
    )
    assert info.cpu_percent is None
    assert info.load1 is None
    assert info.cpus is None
    assert info.hostname is None
    assert info.uptime is None


@pytest.mark.parametrize(
    ("state", "known"), [("ok", True), ("stale", True), ("unknown", False), ("unsupported", False)]
)
def test_host_disk_known_only_when_read(state, known):
    disk = HostDisk.from_api(
        {"state": state, "path": "/", "usedBytes": 10, "totalBytes": 20, "percent": 50.0}
    )
    assert disk.known is known
    assert (disk.path, disk.used, disk.total, disk.percent) == ("/", 10, 20, 50.0)


def test_host_disk_without_percent_is_not_known():
    assert not HostDisk.from_api({"state": "ok"}).known


def test_stack_update_keeps_service_results():
    info = UpdateInfo.from_api(
        {
            "stackName": "media",
            "updateAvailable": True,
            "services": [
                {
                    "serviceName": "web",
                    "containerId": "abc",
                    "image": "nginx:1.27",
                    "currentDigest": "sha256:aa",
                    "remoteDigest": "sha256:bb",
                    "updateAvailable": True,
                },
                "junk",
            ],
        }
    )
    assert info.services == (
        ServiceUpdate(
            name="web",
            container_id="abc",
            image="nginx:1.27",
            current="sha256:aa",
            remote="sha256:bb",
            update_available=True,
        ),
    )

