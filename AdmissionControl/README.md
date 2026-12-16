---
name: AdmissionControl
version: 1.0.0
type: other
acmecseVersion: ">2026.05"
author: Andreas Kraft
assistedBy: Claude (Anthropic)
license: BSD-3-Clause
---

# AdmissionControl

Refuses requests while the CSE's system state is critical, for example while the storage is running low. RETRIEVE and DELETE requests are always accepted, so data can still be read and space can be freed.

The plugin collects the levels (`normal`, `warning`, `critical`) reported by one or more *sources*. Each source has its own rules: the level at which it refuses requests, and which requests it refuses. A request is refused if at least one source has reached its level and its rules apply to the request. Currently the only source is `storage`, reported by the [StorageMonitor](../StorageMonitor/) plugin.

## Installation

Copy `AdmissionControl.py` into your ACME CSE's **external** plugin directory (not the implementation's internal one) - see [Plugin Directories](https://acmecse.net/plugins/PluginsOverview/#plugin-directories) in the ACME CSE documentation for details.

Also install the [StorageMonitor](../StorageMonitor/) plugin, which reports the storage level. Without it, the plugin logs a warning at startup and never refuses a request.

## Configuration

All settings are optional. The general settings are in the `[plugin.AdmissionControl]` section, and the rules of each source are in a subsection named after the source, e.g. `[plugin.AdmissionControl.storage]`. Add these sections to your `acme.ini` to change the defaults:

```ini
[plugin.AdmissionControl]
exemptOriginators=

[plugin.AdmissionControl.storage]
enable=true
blockAt=critical
operations=create
resourceTypes=
```

General settings in `[plugin.AdmissionControl]`:

| Setting | Description | Default |
|---------|-------------|---------|
| `exemptOriginators` | Comma-separated list of originators whose requests are never refused, whatever the source, e.g. the CSE's admin originator. The simple wildcards `*` and `?` are supported, e.g. `/id-mn*`. | empty |

Settings of each source in `[plugin.AdmissionControl.<source>]`:

| Setting | Description | Default |
|---------|-------------|---------|
| `enable` | Whether the source can refuse requests. If disabled, the source's level is ignored. | `true` |
| `blockAt` | The level at which the source refuses requests: `warning` or `critical`. | `critical` |
| `operations` | Comma-separated list of the operations that the source refuses: any of `create`, `update`, `notify`. | `create` |
| `resourceTypes` | Comma-separated list of resource types. If set, the source only refuses CREATE requests for these resource types. Resource types are given by their names (e.g. `cin`, `tsi`, `fci`, case-insensitive) or by their numbers (e.g. `4`). Empty means all resource types. | empty |

A subsection for an unknown source is reported with a warning at startup.

`resourceTypes` only applies to CREATE requests, because only these carry the resource type. If `update` or `notify` is listed in `operations`, these requests are refused for all resource types.

Be careful with refusing `update` requests: registered CSEs may update their registration (`<remoteCSE>`) regularly. Either keep the default `operations=create`, or list the registered CSEs in `exemptOriginators`.

## Usage

### Refused requests

A refused request is answered with the response status code `5000` (INTERNAL_SERVER_ERROR), e.g. HTTP status 500 for HTTP requests. The debug message in the response (`m2m:dbg`) names the sources that refused the request, e.g.:

```
request refused by admission control (storage: critical)
```

The plugin is an interceptor in the CSE's request pre-processing phase. It runs after the CSE's own pre-processing, so that a request with a delayed execution time is checked when it is executed.

### Logging

For each source, the plugin logs a warning when the source starts refusing requests, and an info message when it stops, together with the number of requests the source refused:

```
AdmissionControl: refusing create requests (storage: critical)
AdmissionControl: storage is normal, no longer refusing create requests (42 requests refused)
```

Each refused request is only logged at the *debug* level, so that the log does not grow while the storage is low.

### Sources

| Source | Reported by | Event |
|--------|-------------|-------|
| `storage` | [StorageMonitor](../StorageMonitor/) | `storageLevelChanged`, using the event's `highestLevel` (the highest level of all monitored volumes) |

The plugin only accepts an update of a source if its sequence number (`seq`) is higher than the last one, because events are handled in background threads and may arrive out of order. After a CSE reset, all sources are set back to `normal` until they report again.

## Testing

`checkAdmissionControl.hurl` checks that a CREATE request is refused while the storage level is critical, and that a CREATE request from an exempt originator, and RETRIEVE, UPDATE (with the default settings) and DELETE requests are accepted. The test needs the StorageMonitor plugin and these settings, which make the storage level critical as soon as the CSE starts:

```ini
[plugin.StorageMonitor]
warningPercent=99
criticalPercent=98

[plugin.AdmissionControl]
exemptOriginators=CAdmin
```

The settings of `[plugin.AdmissionControl.storage]` must have their default values.

Shared values (host, port, release version, authorization, the exempt originator) live in `hurl.vars`. Fill in your own `authorization` value there if needed, then run:

```
hurl --test --variables-file hurl.vars checkAdmissionControl.hurl
```

## Notes

- The plugin only sees requests that the CSE's dispatcher processes, i.e. requests from AEs and other CSEs. Internal writes (e.g. from CSE services, statistics, logging, or database backups) and requests to the management interface are not refused. The plugin therefore slows down filling up the storage, but cannot fully prevent it.
- Requests that are forwarded to other CSEs (transit requests) are not refused, because they don't store data locally.
- This plugin was developed with the assistance of Claude (Anthropic).
