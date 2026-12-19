"""Blueprints: they validate, use only what this release has, and the README links resolve.

Blueprints never build their own phone buttons. The buttons of this release (Approve, Deny,
Acknowledge, Install) come from `notify_actions.py`, which checks a single-use token, the tag,
the user and the live state on every tap. A blueprint that sent its own actionable
notification and listened for `mobile_app_notification_action` would skip all of that.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pytest
import yaml
from homeassistant.components.automation.config import async_validate_config_item
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml
from homeassistant.util.yaml.input import Input

from custom_components.mcharbor.const import DOMAIN, EVENT_ACTION, EVENT_ALERT, EVENT_APPROVAL

ROOT = Path(__file__).parent.parent
BLUEPRINTS = ROOT / "blueprints" / "automation" / DOMAIN
README = ROOT / "README.md"
SERVICES = ROOT / "custom_components" / DOMAIN / "services.yaml"

EXPECTED = {
    "container_stopped.yaml",
    "scheduled_update.yaml",
    "alerts_on_phone.yaml",
    "approval_heads_up.yaml",
    "presence_stack.yaml",
    "notify_before_maintenance.yaml",
}

# The entity domains this integration creates (its PLATFORMS), and the other domains a
# blueprint may ask for: who is home, and one helper switch.
OWN_DOMAINS = {"binary_sensor", "button", "calendar", "event", "sensor", "switch", "update"}
OTHER_DOMAINS = {"person", "device_tracker", "input_boolean"}
# Bus events of this release.
OWN_EVENTS = {EVENT_ALERT, EVENT_APPROVAL, EVENT_ACTION}
# Actions a blueprint may call besides `mcharbor.*` (which must be in services.yaml).
CORE_ACTIONS = {
    "notify.notify",
    "update.install",
    "input_boolean.turn_on",
    "input_boolean.turn_off",
    "persistent_notification.create",
    "persistent_notification.dismiss",
}

REPO = "therealmcsparrow/McHarbor-HA"
# raw.githubusercontent.com/<repo>/<ref>/<path> and github.com/<repo>/blob|raw/<ref>/<path>.
# Other github.com paths (actions, releases) name no file.
_REPO_FILE = re.compile(
    rf"^https://(?:raw\.githubusercontent\.com/{REPO}/(?:refs/heads/)?|"
    rf"github\.com/{REPO}/(?:blob|raw)/(?:refs/heads/)?)[^/]+/(?P<path>.+)$"
)
_IMPORT = "my.home-assistant.io"


def _files() -> list[Path]:
    return sorted(BLUEPRINTS.glob("*.yaml"))


def _load(path: Path) -> dict[str, Any]:
    return load_yaml(str(path))


def _input_names(node: Any) -> set[str]:
    """Names of the `!input` references anywhere in a loaded blueprint."""
    found: set[str] = set()
    if isinstance(node, Input):
        found.add(node.name)
    elif isinstance(node, dict):
        for value in node.values():
            found |= _input_names(value)
    elif isinstance(node, list):
        for value in node:
            found |= _input_names(value)
    return found


def _all_strings(node: Any) -> list[str]:
    out: list[str] = []
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for key, value in node.items():
            out.extend(_all_strings(key))
            out.extend(_all_strings(value))
    elif isinstance(node, list):
        for value in node:
            out.extend(_all_strings(value))
    return out


def _steps(sequence: Any) -> list[dict[str, Any]]:
    """Every action step of a sequence, including those nested in choose, if, repeat..."""
    steps: list[dict[str, Any]] = []
    if isinstance(sequence, dict):
        sequence = [sequence]
    if not isinstance(sequence, list):
        return steps
    for step in sequence:
        if not isinstance(step, dict):
            continue
        steps.append(step)
        for key in ("sequence", "then", "else", "default", "parallel"):
            steps.extend(_steps(step.get(key)))
        for option in step.get("choose") or []:
            steps.extend(_steps(option.get("sequence")))
        repeat = step.get("repeat")
        if isinstance(repeat, dict):
            steps.extend(_steps(repeat.get("sequence")))
    return steps


def _triggers(doc: dict[str, Any]) -> list[dict[str, Any]]:
    raw = doc.get("triggers", doc.get("trigger")) or []
    return [raw] if isinstance(raw, dict) else list(raw)


def _service_actions() -> dict[str, dict[str, Any]]:
    return {f"{DOMAIN}.{name}": body for name, body in yaml.safe_load(SERVICES.read_text()).items()}


def _selectors(doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    inputs = doc["blueprint"]["input"]
    flat: dict[str, Any] = {}
    for name, body in inputs.items():
        if isinstance(body, dict) and "input" in body:  # a collapsible section
            flat.update(body["input"])
        else:
            flat[name] = body
    return [
        (name, body["selector"])
        for name, body in flat.items()
        if isinstance(body, dict) and "selector" in body
    ]


def _flat_inputs(doc: dict[str, Any]) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for name, body in doc["blueprint"]["input"].items():
        if isinstance(body, dict) and "input" in body:
            flat.update(body["input"])
        else:
            flat[name] = body
    return flat


def _repo_path(url: str) -> str | None:
    """The file in this repo that a GitHub raw or blob URL names, else None."""
    match = _REPO_FILE.match(url)
    return unquote(match.group("path")) if match else None


# ---- the README link checker (pure, so it is tested on its own) --------------------------

_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REF_LINK = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$", re.MULTILINE)
_HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$", re.MULTILINE)


def _slug(heading: str) -> str:
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def _links(text: str) -> list[str]:
    return _LINK.findall(text) + _REF_LINK.findall(text)


def _import_target(link: str) -> str | None:
    """The `blueprint_url` of a my.home-assistant import link, else None."""
    parsed = urlparse(link)
    if parsed.netloc != _IMPORT or "blueprint_import" not in parsed.path:
        return None
    values = parse_qs(parsed.query).get("blueprint_url")
    return values[0] if values else ""


def _resolve(link: str, anchors: set[str]) -> tuple[bool, str | None]:
    """(ok, repo file the link names). External links are not fetched, so they are ok."""
    if link.startswith("#"):
        return link[1:].lower() in anchors, None
    imported = _import_target(link)
    if imported is not None:
        rel = _repo_path(imported)
        return (rel is not None and (ROOT / rel).is_file()), rel
    if link.startswith(("http://", "https://")):
        rel = _repo_path(link)
        if rel is None:
            return True, None
        return (ROOT / rel).is_file(), rel
    if re.match(r"^[a-z][a-z0-9+.-]*:", link, re.IGNORECASE):  # mailto: and the like
        return True, None
    rel = unquote(link.split("#", 1)[0].split("?", 1)[0])
    if not rel:
        return True, None
    return (ROOT / rel).is_file() or (ROOT / rel).is_dir(), rel


def _check_readme(text: str) -> tuple[list[str], set[str]]:
    """(links that do not resolve, repo files the links name)."""
    anchors = {_slug(h) for h in _HEADING.findall(text)}
    broken: list[str] = []
    files: set[str] = set()
    for link in _links(text):
        ok, rel = _resolve(link, anchors)
        if not ok:
            broken.append(link)
        if rel is not None and ok:
            files.add(rel)
    return broken, files


def _import_link(name: str) -> str:
    raw = f"https://raw.githubusercontent.com/{REPO}/main/blueprints/automation/{DOMAIN}/{name}"
    return f"https://{_IMPORT}/redirect/blueprint_import/?blueprint_url={raw}"


# ---- the blueprints ----------------------------------------------------------------------


def test_the_six_blueprints_exist():
    assert {p.name for p in _files()} == EXPECTED


@pytest.mark.parametrize("path", _files() or [None], ids=lambda p: p.name if p else "none")
def test_blueprints_validate(path):
    assert path is not None, "no blueprint files"
    doc = _load(path)
    BLUEPRINT_SCHEMA(doc)  # raises on a bad blueprint
    blueprint = doc["blueprint"]
    assert blueprint["domain"] == "automation"
    assert blueprint["name"].startswith("McHarbor")
    assert blueprint.get("description")
    # Every !input points at a declared input, and every declared input is used.
    declared = set(_flat_inputs(doc))
    used = _input_names({k: v for k, v in doc.items() if k != "blueprint"})
    assert used <= declared, used - declared
    assert declared <= used, declared - used
    # The import link of the README resolves to this very file.
    source = blueprint["source_url"]
    assert _repo_path(source) == f"blueprints/automation/{DOMAIN}/{path.name}"
    # Every input has a name and a description a person can read.
    for name, body in _flat_inputs(doc).items():
        assert body.get("name"), name
        assert body.get("description"), name


@pytest.mark.parametrize("path", _files() or [None], ids=lambda p: p.name if p else "none")
def test_blueprints_use_only_this_release(path):
    assert path is not None, "no blueprint files"
    doc = _load(path)
    services = _service_actions()

    # Entities: McHarbor's own entity domains, plus a few generic ones.
    for name, selector in _selectors(doc):
        entity = selector.get("entity")
        if entity is None:
            continue
        domains = entity.get("domain", [])
        domains = {domains} if isinstance(domains, str) else set(domains)
        assert domains, f"{name}: name the entity domain"
        if entity.get("integration") == DOMAIN:
            assert domains <= OWN_DOMAINS, (name, domains)
        else:
            assert "integration" not in entity, (name, entity)
            assert domains <= OTHER_DOMAINS, (name, domains)

    # Events: only this release's, and never the phone-button tap.
    for trigger in _triggers(doc):
        if trigger.get("trigger") == "event":
            assert trigger["event_type"] in OWN_EVENTS, trigger
        assert trigger.get("trigger") in {"state", "calendar", "event", "time"}, trigger

    # Actions: this release's, from services.yaml, with the fields it declares.
    for step in _steps(doc.get("actions")):
        action = step.get("action")
        if action is None:
            continue
        if isinstance(action, Input):
            default = _flat_inputs(doc)[action.name].get("default", "")
            assert default in CORE_ACTIONS, (action.name, default)
            continue
        if action.startswith(f"{DOMAIN}."):
            assert action in services, action
            fields = services[action].get("fields", {})
            assert set(step.get("data") or {}) <= set(fields), (action, step.get("data"))
            for key, value in (step.get("data") or {}).items():
                options = fields[key].get("selector", {}).get("select", {}).get("options")
                if options and isinstance(value, str):
                    assert value in options, (action, key, value)
        else:
            assert action in CORE_ACTIONS, action


@pytest.mark.parametrize("path", _files() or [None], ids=lambda p: p.name if p else "none")
def test_blueprints_build_no_phone_buttons(path):
    assert path is not None, "no blueprint files"
    doc = _load(path)
    text = path.read_text(encoding="utf-8")
    assert "mobile_app_notification_action" not in text
    assert "MCHARBOR_" not in text
    assert "authenticationRequired" not in text
    for step in _steps(doc.get("actions")):
        data = step.get("data") or {}
        extra = data.get("data") if isinstance(data, dict) else None
        assert not (isinstance(extra, dict) and ("actions" in extra or "action_data" in extra))
    # No blueprint calls approve or deny: from an automation there is no HA user, so the
    # identity modes `phone_map` and `on_behalf` refuse it, and `basic` would approve
    # for "automation". Approve and Deny stay on the approver phones.
    for step in _steps(doc.get("actions")):
        assert step.get("action") not in (f"{DOMAIN}.approve", f"{DOMAIN}.deny")


def _sample(selector: dict[str, Any]) -> Any:
    (kind, spec), *_ = selector.items()
    spec = spec or {}
    multiple = bool(spec.get("multiple"))
    if kind == "entity":
        domain = spec.get("domain", "sensor")
        domain = domain if isinstance(domain, str) else domain[0]
        value: Any = f"{domain}.sample"
        return [value] if multiple else value
    if kind == "number":
        return spec.get("min", 0)
    if kind == "boolean":
        return False
    if kind == "select":
        options = [o["value"] if isinstance(o, dict) else o for o in spec["options"]]
        return options[:1] if multiple else options[0]
    return "sample"


@pytest.mark.parametrize("path", _files() or [None], ids=lambda p: p.name if p else "none")
async def test_blueprints_become_valid_automations(hass, path):
    """Fill the blueprint in and run the result through HA's own automation validation."""
    assert path is not None, "no blueprint files"
    for domain in ("calendar", "event", "switch", "update", "input_boolean", "person"):
        assert await async_setup_component(hass, domain, {})
    assert await async_setup_component(hass, "notify", {})
    blueprint = Blueprint(
        _load(path), expected_domain="automation", schema=BLUEPRINT_SCHEMA, path=str(path)
    )
    given = {
        name: _sample(body["selector"])
        for name, body in _flat_inputs(blueprint.data).items()
        if "default" not in body and "selector" in body
    }
    config = {"use_blueprint": {"path": path.name, "input": given}}
    inputs = BlueprintInputs(blueprint, config)
    inputs.validate()
    automation = inputs.async_substitute()
    validated = await async_validate_config_item(hass, "sample", automation)
    assert validated is not None
    assert validated.validation_status.name == "OK", validated.validation_error


@pytest.mark.parametrize(
    ("severity", "tell_resolved", "expected"),
    [("critical", True, True), ("info", True, False), ("critical", False, False)],
)
async def test_alerts_on_phone_resolved_follows_severity_filter(
    hass, severity, tell_resolved, expected
):
    """A resolved alert is sent only when its severity passes the filter, like the firing one."""
    from types import SimpleNamespace

    from homeassistant.helpers.template import Template

    doc = _load(BLUEPRINTS / "alerts_on_phone.yaml")
    choose = next(s for s in _steps(doc["actions"]) if "choose" in s)
    branch = next(o for o in choose["choose"] if o.get("alias") == "Resolved")
    template = branch["conditions"][0]["value_template"]
    trigger = SimpleNamespace(
        to_state=SimpleNamespace(attributes={"severity": severity, "event_type": "resolved"})
    )
    variables = {
        "kind": "resolved",
        "severities": ["critical", "warning"],
        "tell_resolved": tell_resolved,
        "trigger": trigger,
    }
    assert Template(template, hass).async_render(variables) is expected


@pytest.mark.parametrize(("model", "expected"), [("Container", True), ("Stack", False)])
async def test_container_stopped_skips_stack_switches(hass, model, expected):
    """The entity selector also lists stack switches; the device model tells them apart."""
    from types import SimpleNamespace

    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.template import Template
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    doc = _load(BLUEPRINTS / "container_stopped.yaml")
    condition = next(c for c in doc["conditions"] if c.get("alias") == "A container, not a stack")
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "thing")}, model=model
    )
    switch = er.async_get(hass).async_get_or_create(
        "switch", DOMAIN, "thing_running", config_entry=entry, device_id=device.id
    )
    trigger = SimpleNamespace(entity_id=switch.entity_id)
    rendered = Template(condition["value_template"], hass).async_render({"trigger": trigger})
    assert rendered is expected


def test_the_device_models_the_blueprint_relies_on_exist():
    text = (ROOT / "custom_components" / DOMAIN / "entity.py").read_text(encoding="utf-8")
    assert 'model="Stack"' in text
    assert 'model="Container"' in text


# ---- the README ---------------------------------------------------------------------------


def test_link_checker_finds_dead_links():
    assert (BLUEPRINTS / "container_stopped.yaml").is_file(), "no blueprint files"
    good = _import_link("container_stopped.yaml")
    text = f"""# Title

## Blueprints

[ok]({good})
[gone]({_import_link("no_such_blueprint.yaml")})
[empty](https://{_IMPORT}/redirect/blueprint_import/)
[file](LICENSE) [missing](docs/missing.md) [here](#blueprints) [lost](#nowhere)
[web](https://example.org/x) [mail](mailto:a@example.org)
[ref]: https://github.com/{REPO}/blob/main/NOPE.md
"""
    broken, files = _check_readme(text)
    assert broken == [
        _import_link("no_such_blueprint.yaml"),
        f"https://{_IMPORT}/redirect/blueprint_import/",
        "docs/missing.md",
        "#nowhere",
        f"https://github.com/{REPO}/blob/main/NOPE.md",
    ]
    assert f"blueprints/automation/{DOMAIN}/container_stopped.yaml" in files
    assert "LICENSE" in files


def test_readme_links_resolve():
    """Every link in the README resolves: import links and relative links to a file here,
    anchors to a heading. With no such links the test has nothing to check and passes."""
    broken, _ = _check_readme(README.read_text(encoding="utf-8"))
    assert broken == []


def test_every_blueprint_is_linked_from_readme():
    assert _files(), "no blueprint files"
    _, files = _check_readme(README.read_text(encoding="utf-8"))
    missing = {f"blueprints/automation/{DOMAIN}/{p.name}" for p in _files()} - files
    assert not missing, missing
