"""Endpoint tests: assert what the server received and what the client parsed."""

from __future__ import annotations

import json as jsonlib
import re

import pytest

from custom_components.mcharbor.api import (
    McHarborApiError,
    McHarborClient,
)
from custom_components.mcharbor.api.models import (
    About,
    Approval,
    Container,
    ContainerStats,
    Environment,
    Health,
    Permissions,
    Stack,
    UpdateInfo,
)

from .conftest import ServerState


def ok(data):
    return {"success": True, "data": data}


def page(items, page_no, total_pages):
    return ok(
        {
            "items": items,
            "total": 99,
            "page": page_no,
            "per_page": 2,
            "total_pages": total_pages,
        }
    )


@pytest.fixture
def timeouts(client: McHarborClient, monkeypatch) -> list[float]:
    """Record the timeout each _request call asks for."""
    seen: list[float] = []
    original = client._request

    async def spy(method, path, **kw):
        seen.append(kw.get("timeout", 15))
        return await original(method, path, **kw)

    monkeypatch.setattr(client, "_request", spy)
    return seen


def last(state: ServerState):
    return state.seen[-1]


async def test_get_about(client, mch_state):
    mch_state.reply("GET", "/api/about", payload=ok({"version": "2026.5.1"}))
    assert await client.get_about() == About(version="2026.5.1")
    assert (last(mch_state).method, last(mch_state).raw_path) == ("GET", "/api/about")


async def test_get_health(client, mch_state):
    mch_state.reply("GET", "/api/health", payload=ok({"status": "ok", "instanceId": "abc"}))
    assert await client.get_health() == Health(instance_id="abc")


async def test_get_license_tier(client, mch_state):
    mch_state.reply("GET", "/api/license/status", payload=ok({"tier": "pro"}))
    assert await client.get_license_tier() == "pro"
    assert last(mch_state).raw_path == "/api/license/status"


async def test_get_license_tier_missing(client, mch_state):
    mch_state.reply("GET", "/api/license/status", payload=ok({}))
    assert await client.get_license_tier() is None


async def test_get_permissions(client, mch_state):
    mch_state.reply(
        "GET",
        "/api/auth/me/permissions",
        payload=ok({"permissions": ["containers.view"], "wildcard": False, "environments": {}}),
    )
    perms = await client.get_permissions()
    assert isinstance(perms, Permissions)
    assert perms.has("containers.view")
    assert last(mch_state).raw_path == "/api/auth/me/permissions"


async def test_get_environments(client, mch_state):
    mch_state.reply(
        "GET",
        "/api/environments",
        payload=ok([{"id": "e1", "name": "Home", "isActive": True, "agentStatus": "connected"}]),
    )
    envs = await client.get_environments()
    assert envs == [
        Environment(id="e1", name="Home", is_active=True, agent_status="connected")
    ]
    assert last(mch_state).method == "GET"


async def test_get_containers(client, mch_state):
    mch_state.reply(
        "GET",
        "/api/containers",
        payload=ok([{"Id": "c1", "Names": ["/web"], "Image": "nginx", "State": "running"}]),
    )
    out = await client.get_containers("e 1")
    assert [c.name for c in out] == ["web"] and isinstance(out[0], Container)
    assert last(mch_state).query == {"env": "e 1", "all": "true"}


async def test_get_container_stats_keyed_by_id(client, mch_state):
    mch_state.reply(
        "GET",
        "/api/containers/stats/summary",
        payload=ok(
            [
                {"id": "c1", "cpuPercent": 1.5, "memPercent": 2.5},
                {"id": "c2", "cpuPercent": 0, "memPercent": 0},
            ]
        ),
    )
    out = await client.get_container_stats("e1")
    assert set(out) == {"c1", "c2"}
    assert out["c1"] == ContainerStats(id="c1", cpu_percent=1.5, mem_percent=2.5)
    assert last(mch_state).query == {"env": "e1"}


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
async def test_container_action(client, mch_state, timeouts, action):
    path = f"/api/containers/c1/{action}"
    mch_state.reply("POST", path, payload=ok(None))
    assert await client.container_action("e1", "c1", action) is None
    seen = last(mch_state)
    assert (seen.method, seen.raw_path, seen.query) == ("POST", path, {"env": "e1"})
    assert seen.body == b""
    assert timeouts == [60]


async def test_container_action_204_succeeds(client, mch_state):
    mch_state.reply("POST", "/api/containers/c1/start", status=204)
    assert await client.container_action("e1", "c1", "start") is None


async def test_container_action_rejects_unknown_action(client, mch_state):
    with pytest.raises(ValueError):
        await client.container_action("e1", "c1", "kill")  # type: ignore[arg-type]
    assert mch_state.seen == []


async def test_container_id_is_path_quoted(client, mch_state):
    mch_state.reply("POST", "/api/containers/a%2Fb/start", payload=ok(None))
    await client.container_action("e1", "a/b", "start")
    assert last(mch_state).raw_path == "/api/containers/a%2Fb/start"


async def test_container_update_uses_recreate_not_update(client, mch_state, timeouts):
    mch_state.reply("POST", "/api/containers/c1/recreate", payload=ok({"id": "new"}))
    assert await client.recreate_container("e1", "c1") is None
    seen = last(mch_state)
    assert seen.raw_path.endswith("/recreate")
    assert not seen.raw_path.endswith("/update")
    assert jsonlib.loads(seen.body) == {"pullImage": True}
    assert seen.query == {"env": "e1"}
    assert timeouts == [300]


async def test_check_container_updates(client, mch_state):
    mch_state.reply(
        "POST",
        "/api/containers/check-updates",
        payload=ok(
            [
                {
                    "containerId": "c1",
                    "updateAvailable": True,
                    "currentDigest": "sha256:a",
                    "remoteDigest": "sha256:b",
                },
                {"containerId": "c2", "updateAvailable": False, "error": "rate limited"},
            ]
        ),
    )
    out = await client.check_container_updates("e1", ["c1", "c2"])
    assert out["c1"] == UpdateInfo(True, "sha256:a", "sha256:b", None)
    assert out["c2"].update_available is False
    assert out["c2"].error == "rate limited"
    seen = last(mch_state)
    assert seen.query == {"env": "e1"}
    assert jsonlib.loads(seen.body) == {"containerIds": ["c1", "c2"]}


async def test_check_container_updates_empty_list_skips_request(client, mch_state):
    assert await client.check_container_updates("e1", []) == {}
    assert mch_state.seen == []


async def test_get_stacks(client, mch_state):
    mch_state.reply(
        "GET",
        "/api/stacks",
        payload=ok([{"id": "s1", "name": "media", "status": "running", "services": []}]),
    )
    out = await client.get_stacks("e1")
    assert [s.name for s in out] == ["media"] and isinstance(out[0], Stack)
    assert last(mch_state).query == {"env": "e1"}


@pytest.mark.parametrize(
    ("action", "timeout"),
    [("up", 300), ("update", 300), ("stop", 60), ("restart", 60)],
)
async def test_stack_action(client, mch_state, timeouts, action, timeout):
    path = f"/api/stacks/my%20stack/{action}"
    mch_state.reply("POST", path, payload=ok({"success": True}))
    assert await client.stack_action("e1", "my stack", action) is None
    seen = last(mch_state)
    assert (seen.method, seen.raw_path, seen.query) == ("POST", path, {"env": "e1"})
    assert timeouts == [timeout]


@pytest.mark.parametrize("action", ["down", "prune", "remove", "reinstall"])
async def test_stack_action_rejects_removal_actions(client, mch_state, action):
    with pytest.raises(ValueError):
        await client.stack_action("e1", "media", action)  # type: ignore[arg-type]
    assert mch_state.seen == []


async def test_check_stack_updates(client, mch_state):
    mch_state.reply(
        "POST",
        "/api/stacks/check-updates",
        payload=ok(
            [
                {"stackName": "media", "updateAvailable": True, "services": []},
                {
                    "stackName": "dns",
                    "updateAvailable": False,
                    "services": [
                        {"serviceName": "a", "updateAvailable": False},
                        {"serviceName": "b", "updateAvailable": False, "error": "rate limited"},
                    ],
                },
            ]
        ),
    )
    out = await client.check_stack_updates("e1", ["media", "dns"])
    assert out["media"].update_available is True
    assert out["media"].error is None
    assert out["dns"].update_available is False
    # McHarbor reports errors per service; the stack keeps the first one.
    assert out["dns"].error == "rate limited"
    seen = last(mch_state)
    assert seen.query == {"env": "e1"}
    assert jsonlib.loads(seen.body) == {"stackNames": ["media", "dns"]}


async def test_check_stack_updates_empty_list_skips_request(client, mch_state):
    # An empty list means "all stacks" to McHarbor, so it must never be sent.
    assert await client.check_stack_updates("e1", []) == {}
    assert mch_state.seen == []


def _alert(n: int) -> dict:
    return {"id": f"a{n}", "alertName": f"n{n}", "state": "firing"}


async def test_firing_alerts_reads_all_pages(client, mch_state):
    async def handler(request):
        from aiohttp import web

        p = int(request.query.get("page", "1"))
        items = [_alert(1), _alert(2)] if p == 1 else [_alert(3)]
        return web.json_response(page(items, p, 2))

    mch_state.on("GET", "/api/alerts/events", handler)
    out = await client.get_firing_alerts()
    assert [a.id for a in out] == ["a1", "a2", "a3"]
    assert [s.query["page"] for s in mch_state.seen] == ["1", "2"]
    assert all(s.query["state"] == "firing" for s in mch_state.seen)
    assert all("per_page" in s.query for s in mch_state.seen)


async def test_firing_alerts_stops_on_empty_page(client, mch_state):
    async def handler(request):
        from aiohttp import web

        p = int(request.query.get("page", "1"))
        # A lying server: claims many pages, but page 2 is empty.
        items = [_alert(1)] if p == 1 else []
        return web.json_response(page(items, p, 50))

    mch_state.on("GET", "/api/alerts/events", handler)
    out = await client.get_firing_alerts()
    assert [a.id for a in out] == ["a1"]
    assert len(mch_state.seen) == 2


async def test_firing_alerts_hard_page_cap(client, mch_state, caplog):
    from custom_components.mcharbor.api.client import MAX_PAGES

    async def handler(request):
        from aiohttp import web

        # A hostile server: never-ending, never-empty pages.
        return web.json_response(page([_alert(1)], 1, 10**9))

    mch_state.on("GET", "/api/alerts/events", handler)
    with caplog.at_level("WARNING", logger="custom_components.mcharbor.api.client"):
        out = await client.get_firing_alerts()
    assert len(out) == MAX_PAGES
    assert len(mch_state.seen) == MAX_PAGES
    assert any("truncated" in r.getMessage() for r in caplog.records)


async def test_firing_alerts_stops_at_last_page(client, mch_state):
    mch_state.reply("GET", "/api/alerts/events", payload=page([_alert(1)], 1, 1))
    assert len(await client.get_firing_alerts()) == 1
    assert len(mch_state.seen) == 1


async def test_get_approval(client, mch_state):
    mch_state.reply(
        "GET", "/api/approvals/ap%2F1", payload=ok({"id": "ap/1", "status": "approved"})
    )
    a = await client.get_approval("ap/1")
    assert isinstance(a, Approval) and a.status == "approved"
    assert last(mch_state).raw_path == "/api/approvals/ap%2F1"


async def test_get_my_approvals_paginated(client, mch_state):
    async def handler(request):
        from aiohttp import web

        p = int(request.query.get("page", "1"))
        items = [{"id": "x1", "status": "pending"}] if p == 1 else [{"id": "x2"}]
        return web.json_response(page(items, p, 2))

    mch_state.on("GET", "/api/approvals/mine", handler)
    out = await client.get_my_approvals("pending")
    assert [a.id for a in out] == ["x1", "x2"]
    assert all(s.query["status"] == "pending" for s in mch_state.seen)


async def test_execute_approval(client, mch_state, timeouts):
    mch_state.reply(
        "POST",
        "/api/approvals/ap1/execute",
        payload=ok({"approval": {"id": "ap1"}, "resultStatus": 200, "response": {}}),
    )
    assert await client.execute_approval("ap1") is None
    seen = last(mch_state)
    assert (seen.method, seen.raw_path, seen.query) == ("POST", "/api/approvals/ap1/execute", {})
    assert timeouts == [300]


async def test_execute_approval_replayed_failure_raises(client, mch_state):
    mch_state.reply(
        "POST",
        "/api/approvals/ap1/execute",
        payload=ok({"approval": {"id": "ap1"}, "resultStatus": 500, "response": {"code": "x"}}),
    )
    with pytest.raises(McHarborApiError) as exc:
        await client.execute_approval("ap1")
    assert exc.value.status == 500


async def test_execute_approval_204_succeeds(client, mch_state):
    mch_state.reply("POST", "/api/approvals/ap1/execute", status=204)
    assert await client.execute_approval("ap1") is None


def test_no_removal_methods():
    pattern = re.compile(r"down|remove|kill|prune|delete", re.IGNORECASE)
    bad = [n for n in dir(McHarborClient) if pattern.search(n)]
    assert bad == []


async def test_api_key_not_in_repr_or_errors(client, mch_state):
    from .conftest import API_KEY

    assert API_KEY not in repr(client)
    with pytest.raises(McHarborApiError) as exc:
        await client.get_about()  # 404: nothing registered
    assert API_KEY not in str(exc.value) and API_KEY not in repr(exc.value)


async def test_get_host_info(client, mch_state):
    mch_state.reply(
        "GET", "/api/metrics/host", payload=ok({"cpuPercent": 5.5, "serverVersion": "27.3.1"})
    )
    info = await client.get_host_info("e 1")
    assert info.cpu_percent == 5.5 and info.docker_version == "27.3.1"
    assert last(mch_state).query == {"env": "e 1"}


async def test_get_host_disk(client, mch_state):
    mch_state.reply(
        "GET",
        "/api/metrics/host/fs",
        payload=ok({"state": "ok", "path": "/", "usedBytes": 1, "totalBytes": 2, "percent": 50}),
    )
    disk = await client.get_host_disk("e1")
    assert disk.known and disk.percent == 50.0
    assert last(mch_state).query == {"env": "e1"}
