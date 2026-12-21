# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- The narrow `approvals.run` permission (McHarbor 2026.12.03 or later) lets a key run approved actions without `account.self.manage`, which still works on older McHarbor. The key-scope list grows from 14 to 15 permissions.
- Options in three steps: what to follow (environments, stacks, containers, labels, with a count of devices and entities), which features to use (with the status of each), and behaviour.
- Container Health and Uptime sensors (`containers.view`).
- Backup sensors: Last backup per container and Failed backups per environment (`backups.view`).
- A Maintenance binary sensor and a Maintenance calendar per environment. The calendar shows only the next run of each window.
- Event entities: Alerts per environment (`firing`, `resolved`) and Approvals per instance (`requested`, `approved`, `denied`, `expired`, `cancelled`, `executed`). The `mcharbor_alert` and `mcharbor_approval` events stay as they were.
- Five actions: `container_action`, `stack_action`, `acknowledge_alert`, `approve` and `deny`. They take entities as targets. The last three need a Home Assistant administrator, or a call without a user (an automation or script).
- A `mcharbor_action` event for every action and phone button.
- Acknowledge alerts, with the new `alerts.acknowledge` permission. It needs the first McHarbor release after 2026.12.02 (expected 2026.12.03).
- Approve with a service-account API key. Deny needs only `approvals.decide`.
- The option **Who McHarbor records as approver**: `basic` (default), `phone_map` and `on_behalf`. See the README for the limits of each.
- Phone notifications for alerts (Acknowledge), updates (Install) and approvals (Approve, Deny), with an option to require the phone to be unlocked for Approve and Install. Not available on Android below 12.
- The option **Voice assistants and AI**: Follow Home Assistant (default), Hide controls, Hide everything. It affects only entities created after the change. Hide controls and Hide everything also hide the entities from the Home Assistant UI and auto-generated dashboards, and the option text says so.
- Six blueprints: container stopped, scheduled update, alerts on phone, approval heads-up, presence stack and notify before maintenance. The README has an import link for each. Container stopped skips stack entities that the entity picker also lists.
- A repair issue when the API key holds a permission that no switched-on feature uses. `approvals.decide` counts as used while Approvals is on, even with Approve off, because Deny uses it.
- README sections for features and permissions, service account setup, identity, phone notifications, Assist and polling.
- Approvals that are decided while Home Assistant reloads still fire their outcome on the Approvals event entity, because the open requests are stored. Turning Approvals off forgets the open requests, so turning it on again starts fresh and nothing fires, on the entity or on phones, for requests decided in between.
- When the Approvals feed gives up on a request after repeated failed lookups, the phone buttons of that request stop working at once.
- A phone button tap with an unknown or forged token fires no `mcharbor_action` event; it is only logged at debug level. A known button that is refused (wrong phone, expired, not an administrator) fires a "denied" event.
- When McHarbor refuses an approval without naming a permission, the message says what to check: the McHarbor API key, or the McHarbor user mapped to your Home Assistant user, needs the approver permission for that request.
- A 403 or 404 on the maintenance windows of one environment stops maintenance polling for that environment only. Its Maintenance sensor and calendar become unavailable and the other environments keep working.
- Backups are not polled while every Last backup and Failed backups entity of an environment is disabled, so a new container's Last backup sensor is not found then either. When one of them is enabled again, the runs are fetched at once.
- The Last backup sensor has an `estimated` attribute. It is true only when McHarbor sent no completion time and the start time is shown instead.
- Acknowledge, Approve, Deny and the phone Install button are refused when they come from an automation or script that a non-admin started, for example by triggering the automation or calling a script. Integration code follows the context chain of events (kept in memory from the start of Home Assistant, across reloads, at most 4096 entries for one hour). Events count, so an automation that an event trigger starts from a non-admin's phone is refused. An automation started by an Assist sentence counts as started by the user who typed or said it; from a voice satellite there is no user, so it is refused. Plain service calls are dropped from the memory before chains. When the memory drops any action of a non-admin or of a sentence before it has expired, calls that cannot be traced are refused until an hour after the last dropped action, and the refusal renews while drops continue. So in a home with more than 4096 user actions inside an hour, of which some are a non-admin's or a sentence's, automation approvals that cannot be traced are refused. If Home Assistant no longer provides the helper that tells a sentence run from other runs, the integration still loads, logs one warning, and refuses every automation run that has no parent context, including runs from a time trigger. An automation that no user started, or whose chain is unknown, still runs. The `mcharbor_action` event has a field `origin_user_id`, set only on Acknowledge, Approve, Deny and Install.
- The features step of the options says "needs one of" for a feature that any one of several permissions unlocks, such as Follow-through (`approvals.run` or `account.self.manage`).

### Changed

- The permissions an API key may hold grow from 10 to 14: `backups.view`, `approvals.view`, `approvals.decide` and `alerts.acknowledge` are new. `backups.manage`, `environments.maintenance`, `alerts.manage` and `scans.*` still count as too broad.
- New data is polled while its feature is on: maintenance state every 60 seconds, maintenance windows every 15 minutes, container health every 15 minutes, backups every 10 minutes, approvals every 30 seconds.
- The README no longer says the integration cannot acknowledge alerts or ships no blueprints.

### Fixed

- Alert entities left in an environment where `alerts.view` is held only for that environment are now removed at the next reload.

### Security

- Phone buttons work once, are tied to the phone's user and notification, and are shown only on administrators' phones. They expire after at most 24 hours and stop working after Home Assistant restarts.
- The integration keeps tokens, button ids and the API key out of its own logs, events and diagnostics. Tokens can appear in Home Assistant's own service-call events and debug logs, so treat backups as sensitive.
- On Android, notification text is hidden on the lock screen.

## [2026.12.8] - 2026-12-15

### Changed

- The option to remove devices of deleted containers and stacks is now set in hours instead of days (0 is never, at most 8760). A value you set in days is converted once, so 2 days becomes 48 hours.
- The README install steps now start with searching for McHarbor in HACS.

### Fixed

- The API key is masked while you type it, both when you set up the integration and when you enter a new key after it was rejected.
- A container that McHarbor recreates during an update stays under its stack. McHarbor loses a container's hand-made stack link when it recreates it, which moved the device from its stack to the environment. As a result, a container you take out of a stack on purpose stays under that stack until the stack is deleted.

## [2026.12.7] - 2026-12-10

### Fixed

- Updates no longer add devices for McHarbor's short-lived helper containers. These run around an update (bind path checks, image scans, secret volumes, host commands) under a random name such as `hungry_wozniak`, so the name alone did not give them away. One-off `docker compose run` containers are ignored too.
- A container that Docker is removing, and lists without a name, no longer becomes a device named after its 64-character id. Devices earlier versions added that way are removed at startup.
- A container's entities stay available while it is updated. During the image pull only a container with a temporary name is left, which was ignored, so every entity became unavailable until the update was done.
- Compose containers are shown under their stack. McHarbor only reports the stack of containers linked to one by hand, and loses that link when an update recreates the container, so containers sat under, or moved back to, the environment.
- A container rename is picked up right away instead of at the next refresh, up to 5 minutes later.

## [2026.12.6] - 2026-12-09

### Fixed

- Update entities show the image's version instead of "current" and "update available" (stacks) or a bare digest (containers). The installed version is the image's version label when it has one, otherwise its tag and short digest; the latest version is the tag and the new image's short digest, because McHarbor does not know the new image's version number. Stacks with several services name the service that has an update and list every updated service in the release notes.
- Updating a stack or container no longer adds an extra device. Docker Compose v2 gives the new container a temporary name made of the replaced container's id and the name (`<short id>_<project>-<service>-1`), and McHarbor runs helper containers (`mcharbor-compose-helper-…`, `mcharbor-agent-recreate-helper-…`) during an update. These names are now ignored, and devices earlier versions added for them are removed at startup.

### Added

- Environment sensors for container counts: Containers stopped, Containers, Stacks, and Containers paused (disabled by default).
- Environment host sensors, with `host.view` on the key: Host CPU, Host memory, Host load, Host disk, Host memory used, Host disk used, Docker version, Operating system and Last boot. Polled every 60 seconds.
- Environment buttons Start all containers, Stop all containers and Restart all containers, with `containers.manage`. Disabled by default. They skip protected containers, and stop and restart skip the Home Assistant container.

### Changed

- README: the API key section now lists `host.view`, has a table of which permission each entity needs, and says that `updates.view` is not needed.

## [2026.12.5] - 2026-12-08

### Added

- Devices of stacks that no longer exist can be deleted from the device page, like those of containers.
- Option **Remove devices of deleted containers and stacks after (days)**: removes the device of a container or stack once it has been gone from McHarbor that long. Off (0) by default.

## [2026.12.4] - 2026-12-08

### Fixed

- Updating (recreating) a container no longer adds an extra device. While McHarbor or Docker Compose recreates a container it briefly has a temporary name (`<name>-old-<time>`, `mcharbor-recreate-…` or `<short id>_<name>`); those are now ignored, and devices earlier versions added for McHarbor's temporary names are removed at startup.
- A container update entity now shows "up to date" as soon as its install finishes, instead of "unknown". The update check looks up the container's new id itself, and runs right away instead of after a delay.
- An update that waited for approval is checked again once it has run, instead of showing "update available" until the next scheduled check.

### Added

- Devices of containers that no longer exist can be deleted from the device page. The README troubleshooting section says how.

## [2026.12.3] - 2026-12-06

### Fixed

- A certificate that cannot be verified now shows its own error, which says to turn off Verify SSL certificate, instead of "Could not connect".
- When setup cannot connect, the Home Assistant log now names the reason (for example connection refused, no route to host, timed out or the HTTP status). The reason never contains the API key.

## [2026.12.2] - 2026-12-06

### Added

- README sections for troubleshooting, removal, example automations and known limitations.

### Changed

- Hassfest check updated to a newer pinned commit.

## [2026.12.1] - 2026-12-06

### Added

- Config flow with URL, API key and SSL check, environment choice, options, reauthentication and reconfigure.
- Devices for instance, environment, stack and container, with live state from McHarbor's event stream. Falls back to polling every 30 seconds while the stream is down, and resyncs every 5 minutes.
- Entities: environment Connected, Containers running and Firing alerts; stack Status, Running, Restart and Update; container State, Running, Restart, CPU, Memory and Update. Container entities are disabled by default.
- Start, stop, restart and update for stacks and containers.
- `mcharbor_alert` event and optional notification for firing and resolved alerts.
- `mcharbor_approval` event, notification and `pending_approval` attribute for actions McHarbor holds for approval. Actions are never retried.
- Key-scope check: a too-broad key raises a repair issue on homelab installs and is refused on commercial installs.
- Diagnostics download with the key, URL, URL credentials and IP addresses redacted.
- Support for McHarbor 2026.11.0 and newer, and Home Assistant 2026.10 to 2026.12.
