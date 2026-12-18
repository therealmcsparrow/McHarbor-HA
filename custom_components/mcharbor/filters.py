"""Include filters: which stacks and containers the integration follows.

Pure logic, no Home Assistant imports. A `Selection` lists stacks, containers and labels to
follow. A container is followed when its stack is listed, its name is listed, or one of its
labels equals a listed `key=value`. A stack is followed when it is listed or any of its
containers is followed. An empty selection follows everything, which is today's behaviour.

Filters apply to stack and container devices only. Environment devices and their entities
are always created.

`estimate` predicts how many devices and entities the platforms create. Its counting rules
live in ONE table, `_RULES`, and must be kept in step with the platform files: a task that
adds an entity to sensor.py, switch.py, button.py or update.py (or a new platform) must
update `_RULES`, or the counts shown in the options flow drift from reality.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from .const import CONF_CONTAINERS, CONF_LABELS, CONF_STACKS


class _ContainerLike(Protocol):
    name: str
    stack_name: str | None
    labels: Mapping[str, str]
    protected: bool


class _StackLike(Protocol):
    type: str
    protected: bool


class _SnapshotLike(Protocol):
    """What `estimate` reads from an environment snapshot (EnvironmentData has it)."""

    containers: Mapping[str, _ContainerLike]
    stacks: Mapping[str, _StackLike]


def _strings(value: object) -> frozenset[str]:
    """The non-empty strings of a list option; anything else gives nothing."""
    if not isinstance(value, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(s.strip() for s in value if isinstance(s, str) and s.strip())


def parse_label(text: str) -> tuple[str, str] | None:
    """`key=value` to (key, value); None without "=" or with an empty key."""
    key, sep, value = text.partition("=")
    key = key.strip()
    return (key, value.strip()) if sep and key else None


@dataclass(frozen=True)
class Selection:
    stacks: frozenset[str] = frozenset()
    containers: frozenset[str] = frozenset()
    labels: frozenset[tuple[str, str]] = frozenset()

    @classmethod
    def from_options(cls, options: Mapping) -> Selection:
        """Read the selection from config entry options.

        Stacks and containers are lists of names; labels are a list of "key=value" strings.
        Malformed input is ignored, never an error: a value that is not a list, an entry that
        is not a string or is empty, and a label without "=" or with an empty key. The label
        value may be empty and may itself contain "=" (the first "=" splits).
        """
        labels = (parse_label(t) for t in _strings(options.get(CONF_LABELS)))
        return cls(
            stacks=_strings(options.get(CONF_STACKS)),
            containers=_strings(options.get(CONF_CONTAINERS)),
            labels=frozenset(pair for pair in labels if pair is not None),
        )

    @property
    def is_empty(self) -> bool:
        return not (self.stacks or self.containers or self.labels)


def follows(
    sel: Selection, *, stack: str | None, container: str | None, labels: Mapping[str, str]
) -> bool:
    """True if the object matches the selection (OR across the three lists).

    For a container, pass its stack name, its name and its labels. A stack device passes
    only `stack`; use `follows_stack` to also follow a stack through its containers.
    """
    if sel.is_empty:
        return True
    if stack is not None and stack in sel.stacks:
        return True
    if container is not None and container in sel.containers:
        return True
    return any(labels.get(key) == value for key, value in sel.labels)


def follows_container(sel: Selection, container: _ContainerLike) -> bool:
    return follows(
        sel, stack=container.stack_name, container=container.name, labels=container.labels
    )


def follows_stack(sel: Selection, stack: str, containers: Iterable[_ContainerLike]) -> bool:
    """True if the stack is selected or any container of it is followed.

    `containers` may hold containers of other stacks; only those in `stack` count.
    """
    if follows(sel, stack=stack, container=None, labels={}):
        return True
    return any(c.stack_name == stack and follows_container(sel, c) for c in containers)


@dataclass(frozen=True)
class Counts:
    devices: int
    entities: int


# ---- counting rules -------------------------------------------------------------------
#
# One row per group of entities the platforms create for one device. `feature` is the key
# in features.py that must be on (None: always). `when` narrows the rows to objects:
#   any        every object
#   open       only objects that are not protected (switch and button factories skip them)
#   managed    only unprotected stacks of type "managed" (update.py skips the others)

_ENV, _STACK, _CONTAINER, _INSTANCE = "environment", "stack", "container", "instance"
# The device kinds, for `gated_feature`.
DEVICE_ENVIRONMENT, DEVICE_STACK, DEVICE_CONTAINER = _ENV, _STACK, _CONTAINER
DEVICE_INSTANCE = _INSTANCE


@dataclass(frozen=True)
class _Rule:
    device: str
    feature: str | None
    entities: int
    when: str = "any"
    source: str = ""  # where the entities are created, for whoever changes them
    # The entities' unique-id keys (`<device identifier>_<key>`), one per entity. Setup
    # uses them to remove the entities of a feature that is switched off.
    keys: tuple[str, ...] = ()


_RULES: tuple[_Rule, ...] = (
    # Environment (never filtered).
    _Rule(_ENV, None, 1, source="binary_sensor.py: connected", keys=("connected",)),
    _Rule(
        _ENV,
        None,
        5,
        source="sensor.py: COUNT_SENSORS",
        keys=(
            "containers_running",
            "containers_stopped",
            "containers_paused",
            "containers_total",
            "stacks_total",
        ),
    ),
    _Rule(
        _ENV,
        "host",
        11,
        source="sensor.py: HOST_SENSORS (10) + last_boot",
        keys=(
            "host_cpu",
            "host_memory",
            "host_memory_used",
            "host_load_1",
            "host_load_5",
            "host_load_15",
            "host_disk",
            "host_disk_used",
            "docker_version",
            "operating_system",
            "last_boot",
        ),
    ),
    _Rule(
        _ENV, "alerts", 1, source="sensor.py: FiringAlertsSensor", keys=("firing_alerts",)
    ),
    _Rule(_ENV, "alerts", 1, source="event.py: AlertsEvent", keys=("alerts",)),
    _Rule(
        _ENV,
        "container_control",
        3,
        source="button.py: EnvironmentContainersButton",
        keys=("start_all_containers", "stop_all_containers", "restart_all_containers"),
    ),
    _Rule(
        _ENV,
        "backups",
        1,
        source="sensor.py: FailedBackupsSensor",
        keys=("failed_backups",),
    ),
    _Rule(
        _ENV,
        "maintenance",
        1,
        source="binary_sensor.py: MaintenanceSensor",
        keys=("maintenance",),
    ),
    _Rule(
        _ENV,
        "maintenance",
        1,
        source="calendar.py: MaintenanceCalendar",
        keys=("maintenance_calendar",),
    ),
    # Instance (one device per config entry; counted once, never filtered).
    _Rule(_INSTANCE, "approvals", 1, source="event.py: ApprovalsEvent", keys=("approvals",)),
    # Stack.
    _Rule(_STACK, None, 1, source="sensor.py: StackStatusSensor", keys=("status",)),
    _Rule(
        _STACK,
        "stack_control",
        2,
        "open",
        "switch.py + button.py: running, restart",
        ("running", "restart"),
    ),
    _Rule(_STACK, "updates", 1, "managed", "update.py: StackUpdate", ("update",)),
    # Container.
    _Rule(
        _CONTAINER,
        None,
        3,
        source="sensor.py: state, cpu, memory",
        keys=("state", "cpu", "memory"),
    ),
    _Rule(
        _CONTAINER,
        "container_control",
        2,
        "open",
        "switch.py + button.py: running, restart",
        ("running", "restart"),
    ),
    _Rule(_CONTAINER, "updates", 1, "open", "update.py: ContainerUpdate", ("update",)),
    _Rule(
        _CONTAINER,
        "health",
        2,
        source="sensor.py: ContainerHealthSensor, ContainerUptimeSensor",
        keys=("health", "uptime"),
    ),
    # Created only for a container that has a backup run, which `estimate` cannot know: it
    # counts every followed container, so with backups on it is an upper bound.
    _Rule(
        _CONTAINER,
        "backups",
        1,
        source="sensor.py: LastBackupSensor (only containers with a run)",
        keys=("last_backup",),
    ),
)


def gated_feature(device: str, key: str) -> str | None:
    """The feature an entity of a `DEVICE_*` kind belongs to, from the key of its unique id.

    None for an entity that is always created and for a key that is not in the table.
    """
    for rule in _RULES:
        if rule.device == device and key in rule.keys:
            return rule.feature
    return None


def _count(device: str, enabled: Collection[str], *, protected: bool, managed: bool) -> int:
    total = 0
    for rule in _RULES:
        if rule.device != device or (rule.feature is not None and rule.feature not in enabled):
            continue
        if rule.when == "open" and protected:
            continue
        if rule.when == "managed" and (protected or not managed):
            continue
        total += rule.entities
    return total


def estimate(
    env_data: Iterable[_SnapshotLike | None], sel: Selection, enabled_features: Collection[str]
) -> Counts:
    """Devices and entities created for the followed objects of these environments.

    `env_data` is one snapshot per environment (`EnvironmentData`; None, as a coordinator
    without data yet, is skipped). `enabled_features` are the keys of the features that
    actually create entities: pass `stack_control` or `container_control` only when the key
    can act (a read-only degrade creates no switches and buttons). Unknown keys add nothing.
    Entities that are disabled by default still count: they exist in the registry.
    """
    devices = 0
    # The instance device is not counted in `devices`, but its entities are, once.
    entities = _count(_INSTANCE, enabled_features, protected=False, managed=False)
    for snapshot in env_data:
        if snapshot is None:
            continue
        devices += 1
        entities += _count(_ENV, enabled_features, protected=False, managed=False)
        containers = list(snapshot.containers.values())
        for name, stack in snapshot.stacks.items():
            if follows_stack(sel, name, containers):
                devices += 1
                entities += _count(
                    _STACK,
                    enabled_features,
                    protected=stack.protected,
                    managed=stack.type == "managed",
                )
        for container in containers:
            if follows_container(sel, container):
                devices += 1
                entities += _count(
                    _CONTAINER, enabled_features, protected=container.protected, managed=False
                )
    return Counts(devices=devices, entities=entities)
