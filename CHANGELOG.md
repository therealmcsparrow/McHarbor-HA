# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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
