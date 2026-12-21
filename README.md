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
- Shows container health and uptime, backup status and maintenance state, with a maintenance calendar.
- Offers event entities for alerts and approvals, and five actions you can call from automations.
- Acknowledges alerts, and approves or denies approvals, from Home Assistant.
- Sends actionable notifications to your phone, and can hide its entities from voice assistants.
- Lets you choose which stacks and containers to follow, and which features to use.
- Comes with six blueprints. See [Blueprints](#blueprints).

See [Features and permissions](#features-and-permissions) for what each one needs.

## What it does not do

- It does not manage VMs, system containers, Kubernetes or Swarm.
- It does not touch workflows, container logs, the browser terminal, or images, volumes and networks.
- It cannot remove anything. There is no stack `down`, and no container remove, kill or prune. This holds even if the key could do these in McHarbor.
- It does not start or stop backups, and it does not change maintenance. Backup and maintenance data is read only.
- It ships no Lovelace dashboard, custom card or sidebar panel.
- It does not change McHarbor in any way.

## Supported versions

| | Supported |
|---|---|
| McHarbor | 2026.11.0 or newer. The current and previous release are supported. Older versions are refused at setup with a message. |
| McHarbor, for acknowledging alerts, approving and the `on_behalf` identity | The first McHarbor release after 2026.12.02 (expected 2026.12.03), which adds the `alerts.acknowledge` permission, API keys for service accounts, and approving on behalf of a named user. On an older McHarbor these features show as unavailable in the options. Everything else works. |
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
| `approvals.run` | Lets Home Assistant run an approved action, and nothing else. Needs McHarbor 2026.12.03 or later. Recommended. |
| `account.self.manage` | Lets Home Assistant run an approved action on an older McHarbor. See the warning below. |
| `backups.view` | Backup sensors. Read only. |
| `approvals.view` | The approvals event entity and phone notifications for approvals. Read only. |
| `approvals.decide` | Deny, and with a service-account key also Approve. See [Service account setup](#service-account-setup). |
| `alerts.acknowledge` | Acknowledge alerts. Needs a McHarbor that has this permission. See [Supported versions](#supported-versions). |
| `updates.view` | Notifications about updates on your phone. Update entities do not need it. |

Permissions can be scoped to environments in McHarbor. The integration checks each environment on its own: an environment where the key lacks `host.view` gets no host sensors, and one where it lacks a `manage` permission gets no control entities for it.

Control entities are only created when the key holds the matching `manage` permission. Without them you get a read-only integration. Update entities still show whether an update is available with only the view permissions; installing one needs `containers.manage` or `stacks.manage`.

Which permission each entity needs:

| Entities | Needs |
|---|---|
| Connected, Containers running, Containers stopped, Containers paused, Containers, Stacks | Required permissions only |
| Stack and container State, Status, CPU, Memory, and Update (check only) | Required permissions only |
| Host CPU, Host memory, Host load, Host disk, Host memory used, Host disk used, Docker version, Operating system, Last boot | `host.view` |
| Firing alerts, `mcharbor_alert` events | `alerts.view` |
| Container Running switch, Restart button, Update install; environment Start, Stop and Restart all containers buttons | `containers.manage` |
| Stack Running switch, Restart button, Update install | `stacks.manage` |
| Running an approved action from Home Assistant | `approvals.run` (McHarbor 2026.12.03 or later) or `account.self.manage` |
| Container Health and Uptime sensors | `containers.view` (a required permission) |
| Last backup, Failed backups | `backups.view` |
| Maintenance binary sensor and calendar | `environments.view` (a required permission) |
| Alerts event entity | `alerts.view` |
| Approvals event entity | `approvals.view` or `approvals.decide` |

After you change the key's permissions in McHarbor, reload the integration entry so Home Assistant reads them again.

> **Warning about `containers.manage` and `stacks.manage`.** In McHarbor these permissions allow much more than start, stop, restart and update. They also allow exec into containers, creating containers, and editing and deploying compose stacks. Home Assistant never does any of this, but a leaked key with these permissions can. That can mean root on the Docker host. Treat a key with either permission like a root credential.
>
> **Recommendation:** if you only want to monitor, create a read-only key with just the required view permissions (`environments.view`, `containers.view`, `stacks.view`, `events.view`). Add `host.view` if you want the host sensors and `alerts.view` if you want alerts. Both are read-only. Do not add any `manage` permission to it.

> **Recommendation for running approved actions:** give the key `approvals.run` (McHarbor 2026.12.03 or later). It lets the key run or cancel its own approval requests and nothing more. Leave it off unless you need to run approved actions from Home Assistant. Without it, Home Assistant still tells you an action was approved, and you run it in McHarbor.
>
> **Warning about `account.self.manage`.** Use this permission only for a McHarbor older than 2026.12.03, which has no `approvals.run`. It lets Home Assistant run an action after someone approves it in McHarbor. It also grants account self-management, which includes password, MFA, profile and sudo. If the key leaks, an attacker could abuse that permission to take over the account. Leave it off unless you need to run approved actions from Home Assistant. Without it, Home Assistant still tells you an action was approved, and you run it in McHarbor. A key that holds `approvals.run` does not need it.

### Key scope: commercial and homelab installs

The integration checks how broad the key is. A key is too broad if it is a wildcard key or holds any permission outside this list of 15: `environments.view`, `containers.view`, `containers.manage`, `stacks.view`, `stacks.manage`, `events.view`, `alerts.view`, `alerts.acknowledge`, `account.self.manage`, `host.view`, `updates.view`, `backups.view`, `approvals.view`, `approvals.decide`, `approvals.run`. Permissions such as `backups.manage`, `environments.maintenance`, `alerts.manage` and `scans.*` stay outside it.

The reverse also applies. If the key holds a permission from this list that no feature you switched on uses, Home Assistant shows a repair issue that names it and the feature that would use it. The integration keeps running.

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

Open the entry and choose **Configure**. The options have three steps, and nothing is saved until the last one. Close the dialog to discard your changes.

1. **What to follow.** Environments, stacks, containers and labels. Leave stacks, containers and labels empty to follow everything. The step shows how many devices and entities your choice gives. Devices of stacks and containers you no longer follow are removed.
2. **Features.** A status line for each feature (on, off, or unavailable and why) and a switch for each one that is available. See [Features and permissions](#features-and-permissions).
3. **Behaviour.** The options in the table below.

| Option | Default | Notes |
|---|---|---|
| Environments | what you chose at setup | At least one |
| Stacks, Containers, Labels | empty (follow everything) | Names of stacks and containers to follow. A container is followed when its stack or its name is listed, or when a label matches. A stack is followed when it is listed or one of its containers is followed. Write labels as `key=value`. Environment and instance entities are always created. |
| Update check interval (hours) | 6 | Minimum 1. Controls how often image update checks run. |
| Alert notifications | on | Turns the Home Assistant notification for new alerts on or off. Events are always sent. |
| Remove devices of deleted containers and stacks after (hours) | 0 | 0 is never. Otherwise a container or stack device is removed once McHarbor has not had it for this many hours (up to 8760). The count survives restarts and starts over if it comes back. An environment that cannot be read never counts as gone. |
| Voice assistants and AI | Follow Home Assistant | See [Assist](#assist-voice-and-ai). |
| Notify targets | none | Phones (`notify.mobile_app_*`) that get notifications about alerts and updates. See [Phone notifications](#phone-notifications). |
| Approver targets | none | Phones that get approval notifications and may approve or deny. Each must also be a notify target. |
| Phone unlock for Approve, Phone unlock for Install | on, on | Ask for the phone to be unlocked before the button works. See [Phone unlock](#phone-unlock). |
| Who McHarbor records as approver | Basic | `basic`, `phone_map` or `on_behalf`. See [Who McHarbor records as approver](#who-mcharbor-records-as-approver). |
| Phone to McHarbor user | empty | One `notify.mobile_app_name=McHarbor user` per entry. Needed for every approver target in the Phone map and On behalf modes. |

## Devices and entities

Devices are nested: instance, then environment, then stack, then container. A container that belongs to no stack sits under its environment.

To avoid flooding Home Assistant, most container entities are disabled by default. The table shows which ones. Enable the ones you want in the entity settings.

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
| Container | Health | Sensor: `healthy`, `unhealthy`, `starting`, `none` | Enabled | view |
| Container | Uptime | Sensor (percent over the last 7 days). Attributes: `outages`, `downtime_minutes`, `last_failure_at`, `observed_days`. | Enabled | view |
| Container | Last backup | Sensor (completion time of the last successful backup; if McHarbor sends none, its start time, and then `estimated` is true). Attributes: `status` of the last run, `plan`, `size`, `error`, `estimated`. Only for containers with at least one backup run. | Enabled | `backups.view` |
| Environment | Failed backups | Sensor (failed runs in the last 24 hours) | Enabled | `backups.view` |
| Environment | Maintenance | Binary sensor, on while the environment is in maintenance. Attributes: `reason`, `until`, `source`. | Enabled | view |
| Environment | Maintenance | Calendar. See [Maintenance calendar](#maintenance-calendar). | Enabled | view |
| Environment | Alerts | Event entity. Types `firing` and `resolved`. | Enabled | `alerts.view` |
| Instance | Approvals | Event entity. Types `requested`, `approved`, `denied`, `expired`, `cancelled` and `executed`. | Enabled | `approvals.view` or `approvals.decide` |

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

## Features and permissions

Each feature needs permissions on the API key. In the options (step 2) you can switch a feature off. A feature the key or McHarbor cannot support shows as unavailable, with the reason, and has no switch. A feature that is on but lacks a write permission still shows data and creates no controls.

| Feature | Permissions | What you get | Default |
|---|---|---|---|
| Containers, stacks and events | the four required permissions | Environments, stacks, containers, their state and live updates | On, no switch |
| Host sensors | `host.view` | Host CPU, memory, load, disk and the other host sensors | On |
| Update entities | `containers.manage` or `stacks.manage` to install | Update entities, and the install | On |
| Stack switches and buttons | `stacks.manage` | Running switch, Restart button, `stack_action` | On |
| Container switches and buttons | `containers.manage` | Running switch, Restart button, `container_action` | On |
| Follow-through on held actions | `approvals.run` (McHarbor 2026.12.03 or later) or `account.self.manage` | Home Assistant runs an action after McHarbor approves it | On |
| Container health | `containers.view` | Health and Uptime sensors | On |
| Backups | `backups.view` | Last backup and Failed backups sensors | On |
| Maintenance | `environments.view` | Maintenance binary sensor and calendar | On |
| Firing alerts sensor | `alerts.view` | Firing alerts sensor, the Alerts event entity and `mcharbor_alert` events | On |
| Acknowledge alerts | `alerts.view` and `alerts.acknowledge` | The `acknowledge_alert` action, and an Acknowledge button on phone alerts | Off |
| Approvals | `approvals.view` or `approvals.decide` | The Approvals event entity. With `approvals.decide`, the `deny` action and the Deny phone button. | On |
| Approve and deny | `approvals.view` or `approvals.decide`, and `approvals.decide` to act; a service-account key | The `approve` action and the Approve phone button. See [Service account setup](#service-account-setup). | Off |
| Notify about updates | `updates.view`, and notify targets | A phone notification with an Install button | Off |
| Notify about alerts | `alerts.view`, and notify targets | A phone notification with an Acknowledge button when you can acknowledge | Off |
| Notify about approvals | `approvals.view` or `approvals.decide`, and approver targets | A phone notification. The Approve button appears only when **Approve and deny** is on and the key is a service-account key. The Deny button appears only when the key has `approvals.decide`. | Off |

An upgrade keeps what you had: everything that existed before stays on, and the new write and notify features start off.

## Service account setup

Home Assistant can approve only with an API key that belongs to a service account. McHarbor already has service accounts (a service principal). They cannot sign in and have no password. Without such a key, the Approve button and the `approve` action stay unavailable. Deny does not need it.

1. In McHarbor, create a user of the kind service account.
2. Give it a role with the permissions you want Home Assistant to have. The key can never hold more than the account's role.
3. On that account, create an API key. Name it **Home Assistant**.
4. In Home Assistant, give the integration this key: reauthenticate it, or add it as a new entry.
5. In the options, switch **Approve and deny** on.

The key needs `approvals.decide`, and still has to stay within the [14 allowed permissions](#key-scope-commercial-and-homelab-installs). McHarbor refuses a request that the service account filed itself. If the key is not a service-account key, or McHarbor is too old to say, Home Assistant shows Approve as needing a service-account key.

## Who McHarbor records as approver

Every approval from Home Assistant reaches McHarbor under the service account. The option **Who McHarbor records as approver** decides how much more McHarbor learns about the person.

| Mode | What McHarbor sees | Limits |
|---|---|---|
| `basic` (default) | The service account approved. The note names the Home Assistant user, and the phone if the tap came from one. | A person who filed a request in McHarbor can approve it from their own phone through Home Assistant. A rule that needs two approvers gets one vote from Home Assistant, however many people tap. |
| `phone_map` | The service account approved. The note names the McHarbor user you linked to the phone, and the Home Assistant user. | Approve is hidden on the requester's own phone, and refused if it comes from there. Approve is also refused for a request that a plugin filed, or that names no requester, because there is no user name to compare. Deny skips these two checks but still needs the phone to be linked. McHarbor still records the service account as the approver. |
| `on_behalf` | McHarbor decides as the McHarbor user you linked to the phone. McHarbor checks that user for self-approval and for the permission, and counts them as a separate approver. | Needs a McHarbor that supports it. Home Assistant offers the mode only then. The named user must hold the permission to decide the request. Needs the phone map too. |

To link phones, fill in **Phone to McHarbor user** in the options, one `notify.mobile_app_name=McHarbor user` per entry. The link is made through the phone's device, so renaming the phone in Home Assistant does not change who it is. Two phones with the same name are refused. In both modes, every approver target needs an entry.

An automation or script has no Home Assistant user. Under `phone_map` and `on_behalf` Home Assistant refuses its approvals. Under `basic` the note says `automation`.

## Who can run what

A tap on a phone button acts as the Home Assistant user who registered that phone.

Container and stack actions run for any user Home Assistant lets call them. Acknowledge, Approve and Deny need a Home Assistant administrator, and so does the Install button on a phone notification. The update entity's own install (`update.install`) follows Home Assistant's normal rules for that action, not this one. The exception is a call with no user, which is how an automation or script runs. If a non-admin started it, for example by triggering the automation, calling a script that triggers it, firing an event it listens for (the phone app can fire any event, so this includes a non-admin's phone), or changing something it watches through a service call, the call is refused in every identity mode, with the same error as for a non-admin. If an administrator started it, it runs. If a sentence started it (an Assist sentence trigger), the user who typed or said it counts: an administrator's sentence in the Assist dialog or the companion app runs, a non-admin's is refused. A sentence from a voice satellite has no user, so the speaker is not known and the call is refused. If nobody started it (a time, state or other trigger that no user caused) or the chain cannot be traced, for example because it is more than an hour since the chain was last seen, it still runs, and the note says `automation`. An unknown origin is not proof of a non-admin, so those are not refused. The one exception is a full memory: the integration remembers the last 4096 contexts, drops plain service calls first and chains only after that, and if it has to drop any action of a non-admin or of a sentence before it has expired (a chain, a state change a user made, or a sentence run that is still waiting), every call it cannot trace is refused until an hour after the last dropped action, with one warning in the log. The refusal renews while drops continue. So in a home with more than 4096 user actions inside an hour, of which some are a non-admin's or a sentence's, automation approvals that cannot be traced are refused for an hour after the last dropped action. If Home Assistant no longer provides the helper that tells a sentence run from other runs, the integration still loads, logs one warning, and refuses every automation run that has no parent context, including runs from a time trigger. The memory starts with Home Assistant and is kept across a reload of the integration. Do not write automations that approve. If you do, whoever can start them can approve, and so can anyone who can cause their trigger without a Home Assistant service call.

Every action and every phone button fires a `mcharbor_action` event on the event bus. It tells you what ran and who ran it.

| Key | Content |
|---|---|
| `action` | The action |
| `source` | `action` or `notification` |
| `entry_id` | The config entry |
| `target` | The target entity |
| `object` | The name of the container, stack, alert or approval |
| `result` | `done`, `held`, `denied`, `failed` or `expired` |
| `user_id`, `user_name` | The Home Assistant user, if there was one |
| `origin_user_id` | Set only on Acknowledge, Approve, Deny and Install. For an automation or script call without a user: the user it traced back to, if one was found. Not set for a direct call or when nobody started it. For a sentence: the user who said it; not set for a sentence from a voice satellite |
| `device` | The notify target of the phone, for a phone button |

The event never holds the API key or a button token.

## Actions

All five take entities as the target. You cannot pass a McHarbor id.

| Action | Target | Fields | Who |
|---|---|---|---|
| `mcharbor.container_action` | An entity of a container | `action`: `start`, `stop` or `restart` | Any user allowed to call actions |
| `mcharbor.stack_action` | An entity of a stack | `action`: `up`, `stop` or `restart` | Any user allowed to call actions |
| `mcharbor.acknowledge_alert` | An Alerts event entity | `alert`: the id from the event data | Administrator |
| `mcharbor.approve` | An Approvals event entity | `approval`: the id from the event data; `note`, optional | Administrator |
| `mcharbor.deny` | An Approvals event entity | `approval`, `note` as above | Administrator |

An alert that McHarbor did not tie to a subject and environment cannot be acknowledged, and gets no Acknowledge button. If McHarbor holds an action for approval, it follows the rules in [Approvals](#approvals).

## Phone notifications

Open the options, step 3. Choose **Notify targets** (the `notify.mobile_app_*` services of your phones) and **Approver targets** (the phones that may approve or deny; each must also be a notify target). Then switch on **Notify about updates**, **Notify about alerts** or **Notify about approvals** in step 2.

- Alerts and updates go to the notify targets. Approvals go to the approver targets.
- A button appears only on the phone of a Home Assistant administrator.
- Each button works once. After a tap, the notification is replaced with the result.
- A button stops working when the request, alert or update is gone, and after at most 24 hours. It also stops working after Home Assistant restarts, because the buttons are kept in memory only.
- Home Assistant checks the live state when you tap. An approval that was already decided is not decided again.

### Phone unlock

Approve and Install ask for the phone to be unlocked before they work. You can switch each one off in the options with **Phone unlock for Approve** and **Phone unlock for Install**. Deny follows the Approve setting. Acknowledge always asks. Unlock is not available on Android below 12.

### Privacy

- The notification text goes through the Google or Apple push service.
- On Android, the text is hidden on the lock screen.
- The tokens behind the buttons show up in Home Assistant's own service-call events and in debug logs. A token gives no power on its own: it works once, only for the phone's user, and only until it expires. Still, treat your Home Assistant backups as sensitive.

## Assist (voice and AI)

The option **Voice assistants and AI** has three values.

| Value | Effect |
|---|---|
| Follow Home Assistant (default) | Home Assistant decides. It exposes new switches to voice by default. |
| Hide controls from voice and AI | Switches, buttons and updates are not exposed. |
| Hide everything | No McHarbor entity is exposed. |

Two things to know before you use the hiding values:

- They also hide the entities from the Home Assistant UI and from auto-generated dashboards, not only from Assist.
- They only affect entities created after you change the option. Entities that already exist keep their exposure and visibility. Change those by hand in their entity settings and in the voice assistant settings.

Approve and Deny are actions, never entities, so Assist cannot reach them.

## Maintenance calendar

The calendar of an environment shows the maintenance in progress and the next run of each enabled maintenance window. McHarbor gives only the next run of a window, so later runs do not appear. A window shows once, not as a repeating series. A maintenance period with no end time shows as ending one hour from now, and that end keeps moving until McHarbor ends the period.

## Polling

New data is polled, not streamed. Each poll runs only when its feature is on.

| Data | Every |
|---|---|
| Maintenance state | 60 seconds |
| Maintenance windows | 15 minutes |
| Container health and uptime | 15 minutes |
| Backups | 10 minutes |
| Approvals | 30 seconds |

Backups are not polled while every Last backup and Failed backups entity of an environment is disabled. A new container's Last backup sensor then does not appear either. Enable one backup entity and the runs are fetched at once.

Alerts (60 seconds) and host sensors (60 seconds) are polled as before. If McHarbor refuses a poll because the key lost a permission, that feature stops until you reload the entry.

## Blueprints

Six blueprints are in `blueprints/automation/mcharbor/`. Use an import link to add one to Home Assistant, then create an automation from it.

| Blueprint | What it does | Import |
|---|---|---|
| Container stopped | Notifies you when a container stays stopped. It can skip maintenance, and can start the container again. | [Import](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://raw.githubusercontent.com/therealmcsparrow/McHarbor-HA/main/blueprints/automation/mcharbor/container_stopped.yaml) |
| Scheduled update | Sends a heads-up when an update appears, then installs it at a time you choose if a helper toggle is on. | [Import](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://raw.githubusercontent.com/therealmcsparrow/McHarbor-HA/main/blueprints/automation/mcharbor/scheduled_update.yaml) |
| Alerts on phone | Sends firing alerts, filtered by severity, to an extra notify service, and updates the message when the alert resolves. | [Import](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://raw.githubusercontent.com/therealmcsparrow/McHarbor-HA/main/blueprints/automation/mcharbor/alerts_on_phone.yaml) |
| Approval heads-up | Sends a heads-up and an outcome message to people who are not approvers. The Approve and Deny buttons come from the integration itself. | [Import](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://raw.githubusercontent.com/therealmcsparrow/McHarbor-HA/main/blueprints/automation/mcharbor/approval_heads_up.yaml) |
| Presence stack | Starts a stack when someone arrives, and stops it after everyone has been away for a while. | [Import](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://raw.githubusercontent.com/therealmcsparrow/McHarbor-HA/main/blueprints/automation/mcharbor/presence_stack.yaml) |
| Notify before maintenance | Notifies you before a maintenance window, and optionally when it ends. Enter the offset in negative seconds. | [Import](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://raw.githubusercontent.com/therealmcsparrow/McHarbor-HA/main/blueprints/automation/mcharbor/notify_before_maintenance.yaml) |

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
   - **With `approvals.run` (McHarbor 2026.12.03 or later) or `account.self.manage`:** Home Assistant runs the approved action once. When McHarbor reports it as `executed`, the event fires and the notification is dismissed. If running it fails, you get a `failed` event and a notification.
   - **Without it:** the notification says "Approved: run it in McHarbor". Home Assistant does not run the action.
5. If Home Assistant loses track of an approval, it sends a `failed` event and tells you to check McHarbor.

Rules that never change:

- Actions are never retried. A held, denied or failed action stays visible. It does not run again on its own.
- After a Home Assistant restart, the integration picks up the approvals that Home Assistant itself requested (it stores their ids) and re-creates their notifications. Approvals that were requested elsewhere, even with the same key's user, are ignored. Home Assistant only runs an approved action that is one of its own start, stop, restart or update calls. An approval that is already approved is never run automatically after a restart. The notification tells you to run it in McHarbor.
- An `approved` state does not fire its own event. You see `executed` or `failed` next, or only the notification when the key lacks both `approvals.run` and `account.self.manage`.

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

- The integration cannot remove anything. See [What it does not do](#what-it-does-not-do).
- The maintenance calendar shows only the next run of each window. See [Maintenance calendar](#maintenance-calendar).
- Phone buttons stop working after Home Assistant restarts and after at most 24 hours. See [Phone notifications](#phone-notifications).
- Every approval from Home Assistant reaches McHarbor under one service account. See [Who McHarbor records as approver](#who-mcharbor-records-as-approver) for what each mode can and cannot tell McHarbor.
- The Assist hiding options only affect entities created after you change them. See [Assist](#assist-voice-and-ai).
- It never retries an action. See [Approvals](#approvals).
- Alerts are polled every 60 seconds, so an alert can show up to a minute late.
- While the event stream is down, state updates arrive every 30 seconds instead of within seconds.
- Image update checks run at most every 6 hours by default, and only for entities you enabled.
- A container you take out of a stack in McHarbor stays under that stack in Home Assistant until the stack is deleted. McHarbor reports this the same way as a container that lost its stack link during an update.
- On commercial, enterprise, trial and NFR installs, and when McHarbor reports a tier it cannot read, a key that is too broad is refused. See [Key scope](#key-scope-commercial-and-homelab-installs).
- Without `approvals.run` (McHarbor 2026.12.03 or later) or `account.self.manage`, Home Assistant cannot run an approved action. You run it in McHarbor.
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
- Leave `approvals.run` and `account.self.manage` off unless you need to run approved actions from Home Assistant. Prefer `approvals.run` (McHarbor 2026.12.03 or later). Use `account.self.manage` only on an older McHarbor, because it also opens password, MFA, profile and sudo.
- Approve works only with a service-account key. Give that account a role with only the permissions you need. See [Service account setup](#service-account-setup).
- Phone buttons are single-use, tied to the phone and its user, and shown only on administrators' phones. See [Phone notifications](#phone-notifications).
- Do not write automations that approve. A non-admin who starts one through a service call or an event (also from the phone app) is refused, and so is one started by a non-admin's Assist sentence or by any sentence from a voice satellite, but automations that nobody started still run, and so does anything started by an administrator. In a home with more than 4096 user actions inside an hour, untraced approvals are refused for an hour after the last dropped action, and the refusal renews while drops continue. See [Who can run what](#who-can-run-what).
- The key is stored in the Home Assistant config entry. It is kept out of logs, diagnostics and error messages.
- Requests carry the header `User-Agent: HomeAssistant-McHarbor/<version>`.
- Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Brand note

The code in this repository is licensed under Apache-2.0. The McHarbor name and logos are not covered by that licence. They stay with their owner, and the licence gives you no right to use them beyond showing this integration in Home Assistant and HACS.

## Changes

See [CHANGELOG.md](CHANGELOG.md).
