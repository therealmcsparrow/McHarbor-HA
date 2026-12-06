# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

First release, version 0.1.0.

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
