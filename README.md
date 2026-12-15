# McHarbor for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![Validate](https://github.com/therealmcsparrow/McHarbor-HA/actions/workflows/validate.yml/badge.svg)](https://github.com/therealmcsparrow/McHarbor-HA/actions/workflows/validate.yml)
[![Tests](https://github.com/therealmcsparrow/McHarbor-HA/actions/workflows/tests.yml/badge.svg)](https://github.com/therealmcsparrow/McHarbor-HA/actions/workflows/tests.yml)
[![GitHub release](https://img.shields.io/github/v/release/therealmcsparrow/McHarbor-HA?include_prereleases)](https://github.com/therealmcsparrow/McHarbor-HA/releases)
[![License](https://img.shields.io/github/license/therealmcsparrow/McHarbor-HA)](LICENSE)

[![Open your Home Assistant instance and open this repository inside HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=therealmcsparrow&repository=McHarbor-HA&category=integration)

A Home Assistant custom integration for [McHarbor](https://github.com/therealmcsparrow/McHarbor), a self-hosted Docker/Compose control plane. It shows your McHarbor environments, Compose stacks and containers in Home Assistant, and lets you start, stop, restart and update them from dashboards and automations.

It talks to McHarbor only through its public HTTP API, with an API key you create. Every action is a normal API call with that key, so McHarbor's permissions, approval rules and audit log apply as they always do.

- Domain: `mcharbor`
- Licence: Apache-2.0 (see [Brand note](#brand-note))

## What it does

- Shows environments, stacks and containers as Home Assistant devices, with live state. The integration listens to McHarbor's event stream, so changes show up within seconds.
- Starts, stops, restarts and updates stacks and containers.
- Turns McHarbor alerts into Home Assistant events and notifications.
- Follows actions that McHarbor holds for approval, and tells you what happened.

## What it does not do

- It does not manage VMs, system containers, Kubernetes or Swarm.
- It does not touch workflows, container logs, the browser terminal, or images, volumes and networks.
- It cannot remove anything. There is no stack `down`, and no container remove, kill or prune. This holds even if the key could do these in McHarbor.
- It cannot acknowledge alerts.
- It ships no Lovelace dashboard, custom card, sidebar panel or blueprints.
- It does not change McHarbor in any way.

## Supported versions

| | Supported |
|---|---|
| McHarbor | 2026.11.0 or newer. The current and previous release are supported. Older versions are refused at setup with a message. |
| Home Assistant | 2026.10 to 2026.12 |

## Install

1. In Home Assistant, open HACS.
2. Search for **McHarbor** and download it.
3. Restart Home Assistant.
4. Go to **Settings > Devices & services > Add integration** and pick **McHarbor**.

If HACS does not list it yet, add it as a custom repository first: open the menu in the top right of HACS, choose **Custom repositories**, enter `https://github.com/therealmcsparrow/McHarbor-HA` and choose the type **Integration**.

## Create the API key

In McHarbor, create an API key and name it **Home Assistant**. The name is what McHarbor's audit log shows for actions that come from Home Assistant.

Give the key only these permissions.

Required:

| Permission | Used for |
|---|---|
| `environments.view` | List environments |
| `containers.view` | Container state and stats, container update checks |
| `stacks.view` | Stack state, stack update checks |
| `events.view` | The live event stream |

Optional:

| Permission | What it adds |
|---|---|
| `host.view` | The environment's host sensors: Host CPU, Host memory, Host load, Host disk, Host memory used, Host disk used, Docker version, Operating system and Last boot. Read-only. |
| `alerts.view` | Alert events, notifications and the Firing alerts sensor |
| `containers.manage` | Container switch, restart button and update install, and the environment's Start all containers, Stop all containers and Restart all containers buttons |
| `stacks.manage` | Stack switch, restart button and update install |
| `account.self.manage` | Lets Home Assistant run an approved action. See the warning below. |

Permissions can be scoped to environments in McHarbor. The integration checks each environment on its own: an environment where the key lacks `host.view` gets no host sensors, and one where it lacks a `manage` permission gets no control entities for it.

Control entities are only created when the key holds the matching `manage` permission. Without them you get a read-only integration. Update entities still show whether an update is available with only the view permissions; installing one needs `containers.manage` or `stacks.manage`.

Not needed: `updates.view`. The integration accepts a key that has it, but never uses it.

Which permission each entity needs:

| Entities | Needs |
|---|---|
| Connected, Containers running, Containers stopped, Containers paused, Containers, Stacks | Required permissions only |
| Stack and container State, Status, CPU, Memory, and Update (check only) | Required permissions only |
| Host CPU, Host memory, Host load, Host disk, Host memory used, Host disk used, Docker version, Operating system, Last boot | `host.view` |
| Firing alerts, `mcharbor_alert` events | `alerts.view` |
| Container Running switch, Restart button, Update install; environment Start, Stop and Restart all containers buttons | `containers.manage` |
| Stack Running switch, Restart button, Update install | `stacks.manage` |
| Running an approved action from Home Assistant | `account.self.manage` |

After you change the key's permissions in McHarbor, reload the integration entry so Home Assistant reads them again.

> **Warning about `containers.manage` and `stacks.manage`.** In McHarbor these permissions allow much more than start, stop, restart and update. They also allow exec into containers, creating containers, and editing and deploying compose stacks. Home Assistant never does any of this, but a leaked key with these permissions can. That can mean root on the Docker host. Treat a key with either permission like a root credential.
>
> **Recommendation:** if you only want to monitor, create a read-only key with just the required view permissions (`environments.view`, `containers.view`, `stacks.view`, `events.view`). Add `host.view` if you want the host sensors and `alerts.view` if you want alerts. Both are read-only. Do not add any `manage` permission to it.

> **Warning about `account.self.manage`.** This permission lets Home Assistant run an action after someone approves it in McHarbor. It also grants account self-management. If the key leaks, an attacker could abuse that permission to take over the account. Leave it off unless you need to run approved actions from Home Assistant. Without it, Home Assistant still tells you an action was approved, and you run it in McHarbor.

### Key scope: commercial and homelab installs

The integration checks how broad the key is. A key is too broad if it is a wildcard key or holds any permission outside this list: `environments.view`, `containers.view`, `containers.manage`, `stacks.view`, `stacks.manage`, `events.view`, `alerts.view`, `account.self.manage`, `host.view`, `updates.view`.

What happens depends on the licence tier McHarbor reports:

| Licence tier | Too broad key |
|---|---|
| `homelab`, `non_commercial`, `unlicensed` | Setup continues. Home Assistant shows a repair issue that explains the risk. |
| `commercial`, `enterprise`, `trial`, `nfr`, or a tier it cannot read | Setup is refused. |

The check runs again every time Home Assistant starts. If a key on a commercial install becomes too broad, the integration raises a repair issue and stops loading until you give it a narrow key.

## Set up

1. Enter the McHarbor URL, for example `https://mcharbor.local:8705` (8705 is McHarbor's default HTTPS port). Do not put a user name, password, query or fragment in it.
2. Paste the API key.
3. Leave **Verify SSL certificate** on. Turn it off only for a self-signed certificate you trust.
4. Choose the environments Home Assistant should follow. You must pick at least one.

One entry covers one McHarbor instance and one key. A second entry for the same instance is refused.

To change the URL or the SSL setting later, use **Reconfigure** on the entry. If McHarbor rejects the key, Home Assistant asks you to reauthenticate with a new one.

### Options

Open the entry and choose **Configure**.

| Option | Default | Notes |
|---|---|---|
| Environments | what you chose at setup | At least one |
| Update check interval (hours) | 6 | Minimum 1. Controls how often image update checks run. |
| Alert notifications | on | Turns the Home Assistant notification for new alerts on or off. Events are always sent. |
| Remove devices of deleted containers and stacks after (hours) | 0 | 0 is never. Otherwise a container or stack device is removed once McHarbor has not had it for this many hours (up to 8760). The count survives restarts and starts over if it comes back. An environment that cannot be read never counts as gone. |

## Devices and entities

Devices are nested: instance, then environment, then stack, then container. A container that belongs to no stack sits under its environment.

To avoid flooding Home Assistant, container entities are disabled by default. Enable the ones you want in the entity settings.

| Device | Entity | Type | Default | Needs |
|---|---|---|---|---|
| Environment | Connected | Binary sensor (connectivity) | Enabled | view |
| Environment | Containers running, Containers stopped, Containers, Stacks | Sensors (counts). Stopped counts `created`, `exited` and `dead` containers. | Enabled | view |
| Environment | Containers paused | Sensor (count) | Disabled | view |
| Environment | Host CPU, Host memory, Host disk | Sensors (percent). Host disk has a `path` attribute. | Enabled | `host.view` |
| Environment | Host load (1 min) | Sensor | Enabled | `host.view` |
| Environment | Host load (5 min), Host load (15 min) | Sensors | Disabled | `host.view` |
| Environment | Host memory used, Host disk used | Sensors (GiB). The `total` attribute holds the size in bytes. | Disabled | `host.view` |
| Environment | Docker version, Operating system, Last boot | Diagnostic sensors. Operating system has `kernel`, `architecture`, `hostname` and `cpus` attributes. | Enabled | `host.view` |
| Environment | Start all containers, Stop all containers, Restart all containers | Buttons | Disabled | `containers.manage` |
| Environment | Firing alerts | Sensor. The `alerts` attribute lists name, severity, subject and message. | Enabled | `alerts.view` |
| Stack | Status | Sensor: `running`, `partial`, `stopped`, `unknown` | Enabled | view |
| Stack | Running | Switch | Enabled | `stacks.manage` |
| Stack | Restart | Button | Enabled | `stacks.manage` |
| Stack | Update | Update | Enabled | `stacks.manage` to install |
| Container | State | Sensor: `created`, `running`, `paused`, `restarting`, `removing`, `exited`, `dead`, `unknown`. The `health` attribute shows the health check result. | Disabled | view |
| Container | Running | Switch | Disabled | `containers.manage` |
| Container | Restart | Button | Disabled | `containers.manage` |
| Container | CPU, Memory | Sensors (percent) | Disabled | view |
| Container | Update | Update | Disabled | `containers.manage` to install |

Notes:

- The stack **Running** switch is on when the stack is `running` or `partial`. Turning it on for a `partial` stack starts the rest.
- Stats are fetched only while at least one CPU or Memory sensor is enabled.
- Update checks cover only the stacks and containers whose update entity is enabled. This keeps you inside registry rate limits.
- McHarbor finds updates by comparing image digests, so the version number of the new image is not known. The installed version is the image's version label (`org.opencontainers.image.version`, for example `1.41.2`) when the image has one, otherwise its tag and the first 12 characters of its digest, for example `latest (3f2a9c81b7d0)`. The latest version is the tag and the new image's digest. A stack with several services names the service that has an update, for example `db: 16.4`, and its release notes list every service with an update.
- Only stacks McHarbor manages get an Update entity. A container update pulls the image and recreates the container.
- Containers and stacks that McHarbor marks as protected (its own components) keep their state sensors but get no switch, button or update entity.
- An offline environment makes only its own entities unavailable. Its **Connected** sensor turns off.
- Host sensors are polled every 60 seconds. Host disk is unavailable when McHarbor cannot read the disk of that host.
- **Start all containers** starts the containers that are `created` or `exited`. **Stop all containers** stops those that are `running`, `paused` or `restarting`. **Restart all containers** restarts the `running` ones. All three skip protected containers, and stop and restart also skip the Home Assistant container itself (an image named `home-assistant` or `homeassistant`), so Home Assistant does not stop itself. If some containers fail, the rest still run and the error names the ones that failed.

## Events

The integration fires two events on the Home Assistant event bus.

### `mcharbor_alert`

Fired when an alert starts firing and when it resolves.

| Key | Content |
|---|---|
| `alert_name` | Name of the alert |
| `severity` | Severity |
| `environment` | Environment name. Empty for instance-level alerts. |
| `subject` | What the alert is about |
| `message` | Alert message |
| `state` | `firing` or `resolved` |
| `url` | Link to the alerts page in McHarbor |

Behaviour:

- Needs `alerts.view`. McHarbor has no alert stream, so the integration checks every 60 seconds.
- Alerts that are already firing when Home Assistant starts do not fire events. They only fill the Firing alerts sensor, so a restart does not flood you.
- Alerts with no environment (instance-level) still fire events. They count in no environment sensor.
- When an alert disappears from the firing list, a `resolved` event fires and its notification is dismissed.

Example, a phone message for critical alerts:

```yaml
automation:
  - alias: "McHarbor critical alert"
    triggers:
      - trigger: event
        event_type: mcharbor_alert
        event_data:
          state: firing
          severity: critical
    actions:
      - action: notify.notify
        data:
          title: "McHarbor: {{ trigger.event.data.alert_name }}"
          message: >-
            {{ trigger.event.data.subject }}
            {{ trigger.event.data.message }}
```

Check the severity values your McHarbor sends and adjust `severity` to match.

### `mcharbor_approval`

Fired as an approval changes state.

| Key | Content |
|---|---|
| `approval_id` | McHarbor's approval id |
| `state` | `pending`, `executed`, `denied`, `expired`, `cancelled` or `failed` |
| `action` | Short text, for example `Stop stack media` |
| `entity_id` | The entity that started the action, or empty if unknown |

Example, a message when an approval is refused or runs out:

```yaml
automation:
  - alias: "McHarbor approval ended badly"
    triggers:
      - trigger: event
        event_type: mcharbor_approval
    conditions:
      - condition: template
        value_template: >-
          {{ trigger.event.data.state in ['denied', 'expired', 'cancelled', 'failed'] }}
    actions:
      - action: persistent_notification.create
        data:
          title: "McHarbor approval {{ trigger.event.data.state }}"
          message: "{{ trigger.event.data.action }}"
```

## Approvals

McHarbor can hold an action until someone approves it. When that happens:

1. Home Assistant raises a notification, fires `mcharbor_approval` with `state: pending`, and sets a `pending_approval` attribute on the entity. The attribute holds the approval id. The call does not fail.
2. Every 30 seconds it checks the approval, until it ends or expires.
3. If the approval ends as `denied`, `expired` or `cancelled`, you get a notification and an event, and the attribute clears.
4. If it is approved:
   - **With `account.self.manage`:** Home Assistant runs the approved action once. When McHarbor reports it as `executed`, the event fires and the notification is dismissed. If running it fails, you get a `failed` event and a notification.
   - **Without it:** the notification says "Approved: run it in McHarbor". Home Assistant does not run the action.
5. If Home Assistant loses track of an approval, it sends a `failed` event and tells you to check McHarbor.

Rules that never change:

- Actions are never retried. A held, denied or failed action stays visible. It does not run again on its own.
- After a Home Assistant restart, the integration picks up the approvals that Home Assistant itself requested (it stores their ids) and re-creates their notifications. Approvals that were requested elsewhere, even with the same key's user, are ignored. Home Assistant only runs an approved action that is one of its own start, stop, restart or update calls. An approval that is already approved is never run automatically after a restart. The notification tells you to run it in McHarbor.
- An `approved` state does not fire its own event. You see `executed` or `failed` next, or only the notification when the key lacks `account.self.manage`.

Any other failure raises an error in Home Assistant. A refused permission names the permission the key lacks.

## Troubleshooting

### Setup fails

| Message | What to do |
|---|---|
| Could not connect to McHarbor | Check the URL and port (McHarbor's default is 8705) and that McHarbor is running. Check that the Home Assistant host can reach it, for example with `curl -k https://<host>:8705/api/health` from the Home Assistant terminal. The Home Assistant log names the reason. If the server is down when Home Assistant starts, the entry retries on its own. |
| McHarbor's certificate could not be verified | McHarbor uses a self-signed certificate by default. Turn off **Verify SSL certificate**, or give McHarbor a certificate Home Assistant trusts. |
| Enter a full URL | The URL must start with `http://` or `https://`. Remove any user name, password, query or fragment. |
| McHarbor rejected the API key | Check that you pasted the whole key and that it was not revoked in McHarbor. |
| McHarbor is too old | Update McHarbor. See [Supported versions](#supported-versions). |
| The API key lacks these permissions | Add the listed permissions to the key. See [Create the API key](#create-the-api-key). |
| The API key is too broad | Create a narrower key. See [Key scope](#key-scope-commercial-and-homelab-installs). |
| This API key cannot see any environment | Give the key access to at least one environment. |
| The URL or key belongs to a different McHarbor instance | You are reauthenticating or reconfiguring with a URL or key from another instance. Use the original one. |

### Home Assistant and McHarbor on the same host (macvlan)

If Home Assistant runs in Docker on a macvlan network on the same machine as McHarbor, Home Assistant cannot reach McHarbor, even though every other machine can. Docker blocks traffic between a host and its own macvlan containers. Setup then fails with "Could not connect", and `curl -k https://<mcharbor-host>:8705/api/health` from the Home Assistant terminal times out.

If McHarbor runs in Docker, the fix is to connect the McHarbor container to the same macvlan network. Containers on one macvlan network can reach each other, so McHarbor gets a LAN address next to Home Assistant. The web interface and the agents keep working on the old address.

**In McHarbor (GUI)**

1. Open **Networks** and choose the macvlan network that Home Assistant uses.
2. Under **Connected Containers**, choose **Connect**, select the McHarbor container, and choose **Connect** again. The container is not restarted.
3. Read McHarbor's new address in the **IPv4 Address** column.
4. In Home Assistant, set up the integration with `https://<that address>:8705`.

The GUI does not set a fixed address, and the connection is lost when the McHarbor container is recreated, for example by an update. For a lasting setup, use the compose file below.

**In the compose file (YAML)**

Pick a free LAN address outside your DHCP range for McHarbor (`<mcharbor-ip>` below). Add the macvlan network to the McHarbor service, keep the networks it already has, and recreate the container with `docker compose up -d`:

```yaml
services:
  mcharbor:
    networks:
      default: {}
      lan:
        ipv4_address: <mcharbor-ip>

networks:
  lan:
    external: true
    name: <macvlan-network>
```

`docker network ls --filter driver=macvlan` lists the macvlan network names. If the service already lists networks, add `lan` next to them instead of `default`. Without compose, `docker network connect --ip <mcharbor-ip> <macvlan-network> <mcharbor-container>` does the same until the container is recreated.

Check from the Home Assistant terminal with `curl -k https://<mcharbor-ip>:8705/api/health`, then set up the integration with `https://<mcharbor-ip>:8705`.

McHarbor is now also reachable from the whole LAN at the new address, as it already is at the host's address on port 8705.

**When McHarbor is installed natively (no container)**

McHarbor then runs on the host itself, so there is no container to connect. Instead, give the host a small macvlan interface (a "shim") on the same network. The host and Home Assistant can talk through it. A native install listens on port 8705 on all host addresses, so McHarbor is reachable at the shim's address.

You need the macvlan network's parent interface (`docker network inspect <macvlan-network> -f '{{.Options.parent}}'`; `<parent-interface>` below), a free LAN address for the shim outside your DHCP range (`<shim-ip>` below), and Home Assistant's address (`<ha-ip>` below).

Save this as `/etc/systemd/system/mcharbor-shim.service`:

```ini
[Unit]
Description=macvlan shim so the host can reach its macvlan containers
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/sbin/ip link add mcharbor-shim link <parent-interface> type macvlan mode bridge
ExecStart=/sbin/ip addr add <shim-ip>/32 dev mcharbor-shim
ExecStart=/sbin/ip link set mcharbor-shim up
ExecStart=/sbin/ip route add <ha-ip>/32 dev mcharbor-shim
ExecStop=/sbin/ip link del mcharbor-shim

[Install]
WantedBy=multi-user.target
```

Then run `systemctl daemon-reload && systemctl enable --now mcharbor-shim`. Check from the Home Assistant terminal with `curl -k https://<shim-ip>:8705/api/health`, then set up the integration with `https://<shim-ip>:8705`.

If the service fails to start, `journalctl -u mcharbor-shim -n 30` shows the reason:

- **`Cannot find device "<name>"`**: the parent interface name is wrong. `ip -br link` lists the host's interfaces. A macvlan interface already on the host shows its parent after the `@`, for example `mcharbor-ab12cd@enp1s0` means the parent is `enp1s0`. Otherwise use the wired interface that is `UP` and holds the host's LAN address; macvlan does not work over Wi-Fi (`wl...`). Fix the name in the unit file, then run `systemctl daemon-reload && systemctl restart mcharbor-shim`.
- **`RTNETLINK answers: File exists`**: an earlier attempt left the shim or its route in place. Remove it with `ip link del mcharbor-shim` and restart the service.
- **`permission denied while trying to connect to the docker API`** when running `docker network inspect`: your user is not in the `docker` group. Run the command with `sudo`.

The shim also works when McHarbor runs in Docker with its port published, if you prefer not to change McHarbor's networks. Another way out is to run Home Assistant with `network_mode: host`. Home Assistant then uses the host's address, so anything that points at its old address must change.

### The key stops working

If McHarbor rejects the key after setup, Home Assistant starts a reauthentication. Open **Settings > Devices & services**, choose **Reauthenticate** on McHarbor, and enter a new key. This happens when you revoke or delete the key.

If a key on a commercial install becomes too broad, the integration shows a repair issue and does not load. Create a narrow key and reauthenticate with it. On a homelab install the repair issue is a warning and the integration keeps running.

### Entities and events

- **Live updates stop.** If the event stream drops, the integration retries with a wait that grows from 2 seconds up to 5 minutes. While it is down, it polls McHarbor every 30 seconds. When the stream is back, it resyncs every 5 minutes. Entities stay available during this. If it does not recover, check that McHarbor is reachable and that the key still has `events.view`.
- **One environment is unavailable.** Only that environment's entities go unavailable, and its **Connected** sensor turns off. The rest keep working.
- **Container entities are missing.** They are disabled by default. Enable them in the entity settings. See [Devices and entities](#devices-and-entities).
- **A device for a container or stack that no longer exists.** Deleting or renaming a container or stack in McHarbor does not remove it from Home Assistant: the device stays and its entities become unavailable. Open the device and choose **Delete**; this works only while the container or stack is gone. To have this done for you, set **Remove devices of deleted containers and stacks after (hours)** in the integration's options. A container that McHarbor recreates during an update stays under its stack, even when McHarbor loses the link to it. Devices that earlier versions added during a container or stack update (names ending in `-old-` and a number, starting with `mcharbor-recreate-`, `mcharbor-compose-helper-` or `mcharbor-agent-recreate-helper-`, starting with a 12-character container id and `_`, or consisting of a 64-character container id) are removed when Home Assistant starts. Devices with a random name such as `hungry_wozniak`, from McHarbor's short-lived helper containers, are no longer added, but existing ones cannot be told from your own containers: delete those once.
- **No switch, button or update entity.** The key needs `containers.manage` or `stacks.manage`, and protected items never get them. Change the key, then reload the entry.
- **No host sensors.** The key needs `host.view`. Change the key, then reload the entry.
- **No alert events.** The key needs `alerts.view`. Alerts that were already firing at startup do not fire events. See [Events](#events).

### Actions fail or do not run

- An error that names a permission means the key lacks it. Add it in McHarbor.
- Any other error says McHarbor could not run the action. Turn on debug logging (below) and read the log.
- If the entity has a `pending_approval` attribute, McHarbor is holding the action. Approve it in McHarbor. See [Approvals](#approvals).
- Home Assistant never retries an action. Run it again yourself.

### Debug logging

Add this to `configuration.yaml` and restart, or use the `logger.set_level` action:

```yaml
logger:
  logs:
    custom_components.mcharbor: debug
```

The log does not contain the API key. Next, download the diagnostics (see [Diagnostics](#diagnostics)).

### Report a problem

Open an issue with the bug report form on GitHub. Attach the diagnostics file and the relevant log lines. Report security problems privately, as described in [SECURITY.md](SECURITY.md).

## Diagnostics

Open the entry in **Settings > Devices & services** and choose **Download diagnostics**. The file contains counts and flags only: McHarbor version, licence tier, the key's permission names, and per environment the number of containers and stacks and whether the stream is connected. It redacts the API key, the URL, URL credentials and IP addresses. It does not name your stacks, containers or hosts.

## Example automations

Entity IDs below are placeholders. Yours come from your stack names, for example `button.media_stack_restart`. For more examples see [Events](#events).

A notification when an alert fires:

```yaml
automation:
  - alias: "McHarbor alert notice"
    triggers:
      - trigger: event
        event_type: mcharbor_alert
        event_data:
          state: firing
    actions:
      - action: persistent_notification.create
        data:
          title: "McHarbor: {{ trigger.event.data.alert_name }}"
          message: >-
            {{ trigger.event.data.environment }}
            {{ trigger.event.data.subject }}
            {{ trigger.event.data.message }}
```

Restart a stack every night at 04:00. This needs `stacks.manage`:

```yaml
automation:
  - alias: "Restart media stack at night"
    triggers:
      - trigger: time
        at: "04:00:00"
    actions:
      - action: button.press
        target:
          entity_id: button.media_stack_restart
```

A notification when an action waits for approval:

```yaml
automation:
  - alias: "McHarbor approval pending"
    triggers:
      - trigger: event
        event_type: mcharbor_approval
        event_data:
          state: pending
    actions:
      - action: persistent_notification.create
        data:
          title: "McHarbor needs an approval"
          message: "{{ trigger.event.data.action }}"
```

## Known limitations

- The integration cannot remove anything or acknowledge alerts. See [What it does not do](#what-it-does-not-do).
- It never retries an action. See [Approvals](#approvals).
- Alerts are polled every 60 seconds, so an alert can show up to a minute late.
- While the event stream is down, state updates arrive every 30 seconds instead of within seconds.
- Image update checks run at most every 6 hours by default, and only for entities you enabled.
- A container you take out of a stack in McHarbor stays under that stack in Home Assistant until the stack is deleted. McHarbor reports this the same way as a container that lost its stack link during an update.
- On commercial, enterprise, trial and NFR installs, and when McHarbor reports a tier it cannot read, a key that is too broad is refused. See [Key scope](#key-scope-commercial-and-homelab-installs).
- Without `account.self.manage`, Home Assistant cannot run an approved action. You run it in McHarbor.
- Tests run against Home Assistant 2026.10.x. Later releases up to 2026.12 are listed as supported, but have not been tested in CI. The minimum is 2026.10.0.

## Remove the integration

1. Go to **Settings > Devices & services** and open **McHarbor**.
2. Open the menu (three dots) next to the entry and choose **Delete**.

Home Assistant removes the entry's devices and entities, the repair issues, and the stored approval ids. Automations that use these entities are not changed. Fix or delete them yourself.

To remove the code as well:

1. Open HACS, find **McHarbor**, and choose **Remove** from its menu.
2. Restart Home Assistant.

Finally, open McHarbor and revoke the **Home Assistant** API key. Deleting the integration does not revoke it.

## Security notes

- `containers.manage` and `stacks.manage` also allow exec, creating containers and compose edits in McHarbor. A leaked key with them can mean root on the Docker host. Use a read-only key if you only need monitoring.
- Use a narrow key named "Home Assistant" and give it only what you need. See [Create the API key](#create-the-api-key).
- Leave `account.self.manage` off unless you need to run approved actions from Home Assistant.
- The key is stored in the Home Assistant config entry. It is kept out of logs, diagnostics and error messages.
- Requests carry the header `User-Agent: HomeAssistant-McHarbor/<version>`.
- Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Brand note

The code in this repository is licensed under Apache-2.0. The McHarbor name and logos are not covered by that licence. They stay with their owner, and the licence gives you no right to use them beyond showing this integration in Home Assistant and HACS.

## Changes

See [CHANGELOG.md](CHANGELOG.md).
