# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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
