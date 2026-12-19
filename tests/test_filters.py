"""Include filters: which stacks and containers the integration follows."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from custom_components.mcharbor.api.models import Container, Stack
from custom_components.mcharbor.const import CONF_CONTAINERS, CONF_LABELS, CONF_STACKS
from custom_components.mcharbor.filters import (
    _RULES,
    DEVICE_CONTAINER,
    DEVICE_ENVIRONMENT,
    DEVICE_INSTANCE,
    DEVICE_STACK,
    Counts,
    Selection,
    estimate,
    follows,
    follows_stack,
    gated_feature,
)

FIXTURES = Path(__file__).parent / "fixtures"
ALL = Selection.from_options({})


def _sel(stacks=(), containers=(), labels=()):
    return Selection(frozenset(stacks), frozenset(containers), frozenset(labels))


def _fixture_env():
    containers = [
        Container.from_api(d) for d in json.loads((FIXTURES / "containers.json").read_text())
    ]
    stacks = [Stack.from_api(d) for d in json.loads((FIXTURES / "stacks.json").read_text())]
    return SimpleNamespace(
        containers={c.name: c for c in containers}, stacks={s.name: s for s in stacks}
    )


def test_rule_keys_match_entity_counts_and_are_unique():
    seen: set[tuple[str, str]] = set()
    for rule in _RULES:
        assert len(rule.keys) == rule.entities, rule
        for key in rule.keys:
            assert (rule.device, key) not in seen, key
            seen.add((rule.device, key))


def test_gated_feature_maps_unique_id_keys():
    assert gated_feature(DEVICE_STACK, "running") == "stack_control"
    assert gated_feature(DEVICE_CONTAINER, "running") == "container_control"
    assert gated_feature(DEVICE_CONTAINER, "update") == "updates"
    assert gated_feature(DEVICE_ENVIRONMENT, "host_cpu") == "host"
    assert gated_feature(DEVICE_ENVIRONMENT, "last_boot") == "host"
    assert gated_feature(DEVICE_ENVIRONMENT, "firing_alerts") == "alerts"
    assert gated_feature(DEVICE_ENVIRONMENT, "stop_all_containers") == "container_control"
    assert gated_feature(DEVICE_ENVIRONMENT, "alerts") == "alerts"
    assert gated_feature(DEVICE_INSTANCE, "approvals") == "approvals"
    assert gated_feature(DEVICE_INSTANCE, "something_else") is None
    # Always created, or not ours: never gated.
    assert gated_feature(DEVICE_ENVIRONMENT, "connected") is None
    assert gated_feature(DEVICE_CONTAINER, "cpu") is None
    assert gated_feature(DEVICE_STACK, "something_else") is None


def test_empty_follows_all():
    assert ALL.is_empty
    assert follows(ALL, stack=None, container="anything", labels={})
    assert follows(ALL, stack="media", container=None, labels={"a": "b"})
    assert follows(_sel(), stack=None, container=None, labels={})


def test_nonempty_follows_only_matches():
    sel = _sel(containers={"plex"})
    assert not sel.is_empty
    assert follows(sel, stack=None, container="plex", labels={})
    assert not follows(sel, stack=None, container="other", labels={})
    assert not follows(sel, stack=None, container=None, labels={})


def test_stack_selects_its_containers():
    sel = _sel(stacks={"media"})
    assert follows(sel, stack="media", container="plex", labels={})
    assert not follows(sel, stack="other", container="x", labels={})
    assert not follows(sel, stack=None, container="x", labels={})


def test_label_match_key_value():
    sel = _sel(labels={("tier", "gold")})
    assert follows(sel, stack=None, container="a", labels={"tier": "gold", "x": "y"})
    assert not follows(sel, stack=None, container="a", labels={"tier": "silver"})
    assert not follows(sel, stack=None, container="a", labels={"other": "gold"})
    assert not follows(sel, stack=None, container="a", labels={})


def test_match_is_or_across_lists():
    sel = _sel(stacks={"media"}, containers={"solo"}, labels={("k", "v")})
    assert follows(sel, stack="media", container="a", labels={})
    assert follows(sel, stack=None, container="solo", labels={})
    assert follows(sel, stack=None, container="a", labels={"k": "v"})
    assert not follows(sel, stack="x", container="a", labels={"k": "w"})


def test_stack_followed_by_name_or_any_container():
    sel = _sel(containers={"plex"})
    plex = SimpleNamespace(name="plex", stack_name="media", labels={})
    other = SimpleNamespace(name="other", stack_name="tools", labels={})
    members = [plex, other]
    assert follows_stack(sel, "media", members)
    assert not follows_stack(sel, "tools", members)
    assert follows_stack(_sel(stacks={"tools"}), "tools", [])
    assert follows_stack(ALL, "anything", [])
    by_label = _sel(labels={("k", "v")})
    tagged = SimpleNamespace(name="t", stack_name="s", labels={"k": "v"})
    assert follows_stack(by_label, "s", [tagged])


def test_from_options_reads_lists():
    sel = Selection.from_options(
        {CONF_STACKS: ["a"], CONF_CONTAINERS: ["b", "c"], CONF_LABELS: ["k=v", "x=y=z"]}
    )
    assert sel.stacks == {"a"}
    assert sel.containers == {"b", "c"}
    assert sel.labels == {("k", "v"), ("x", "y=z")}


def test_from_options_ignores_malformed():
    sel = Selection.from_options(
        {
            CONF_STACKS: "not-a-list",
            CONF_CONTAINERS: ["ok", "", 5, None],
            CONF_LABELS: ["novalue", "=v", "  ", 3, " k = v "],
        }
    )
    assert sel.stacks == frozenset()
    assert sel.containers == {"ok"}
    assert sel.labels == {("k", "v")}
    assert Selection.from_options({CONF_LABELS: ["bad"]}).is_empty


# Fixture: one environment; stack "media" (managed, unprotected) with container "plex";
# container "mcharbor" is protected and in no stack.
CORE = frozenset()
EVERYTHING = frozenset(
    {"host", "alerts", "approvals", "updates", "stack_control", "container_control"}
)


def test_estimate_matches_fixture():
    snap = _fixture_env()
    # Environment: connected + 5 counts = 6. Stack: status = 1. Containers: 3 sensors each.
    assert estimate([snap], ALL, CORE) == Counts(devices=4, entities=6 + 1 + 3 + 3)
    # All features: env +11 host +2 alerts (sensor, event) +3 bulk buttons; stack +switch
    # +button +update; plex +switch +button +update; mcharbor is protected (no
    # switch/button/update). The approvals event is one per instance: +1 once.
    assert estimate([snap], ALL, EVERYTHING) == Counts(devices=4, entities=22 + 4 + 6 + 3 + 1)


def test_estimate_per_feature():
    snap = _fixture_env()
    base = estimate([snap], ALL, CORE).entities
    assert estimate([snap], ALL, {"host"}).entities == base + 11
    assert estimate([snap], ALL, {"alerts"}).entities == base + 2
    assert estimate([snap], ALL, {"updates"}).entities == base + 2
    assert estimate([snap], ALL, {"stack_control"}).entities == base + 2
    assert estimate([snap], ALL, {"container_control"}).entities == base + 3 + 2
    assert estimate([snap], ALL, {"approvals"}).entities == base + 1
    # Unknown feature keys add nothing.
    assert estimate([snap], ALL, {"no_such_feature"}).entities == base


def test_estimate_discovered_stack_has_no_update_entity():
    snap = _fixture_env()
    snap.stacks["media"] = Stack.from_api({"name": "media", "type": "discovered"})
    base = estimate([snap], ALL, CORE).entities
    # Only the container's update entity remains.
    assert estimate([snap], ALL, {"updates"}).entities == base + 1


def test_estimate_applies_selection_to_stacks_and_containers_only():
    snap = _fixture_env()
    sel = _sel(containers={"plex"})
    # plex followed, and with it its stack; mcharbor and nothing else dropped; env stays.
    assert estimate([snap], sel, CORE) == Counts(devices=3, entities=6 + 1 + 3)
    none = _sel(stacks={"nothing"})
    assert estimate([snap], none, EVERYTHING) == Counts(devices=1, entities=22 + 1)


def test_estimate_stack_selected_by_name_without_container_match():
    snap = _fixture_env()
    sel = _sel(stacks={"media"})
    # The stack and its container plex; the standalone protected container is not followed.
    assert estimate([snap], sel, CORE) == Counts(devices=3, entities=6 + 1 + 3)


def test_estimate_sums_environments_and_skips_missing_data():
    snap = _fixture_env()
    one = estimate([snap], ALL, CORE)
    two = estimate([snap, None, snap], ALL, CORE)
    assert two == Counts(devices=one.devices * 2, entities=one.entities * 2)
    # The instance's own entities are counted once, however many environments there are.
    with_approvals = {"approvals"}
    assert (
        estimate([snap, snap], ALL, with_approvals).entities
        == estimate([snap], ALL, with_approvals).entities * 2 - 1
    )
