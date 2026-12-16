---
name: StorageMonitor
version: 1.0.0
type: other
acmecseVersion: ">2026.05"
author: Andreas Kraft
assistedBy: Claude (Anthropic)
license: BSD-3-Clause
---

# StorageMonitor

Monitors the free space of the volumes that hold the CSE's directories, and raises the event `storageLevelChanged` when the free space of a volume falls below, or rises again above, a configured threshold. Other plugins can listen to this event, e.g. to send a notification or to refuse requests while the storage is low.

The plugin only monitors and reports. It does not change the CSE's behaviour.

## Installation

Copy `StorageMonitor.py` into your ACME CSE's **external** plugin directory (not the implementation's internal one) - see [Plugin Directories](https://acmecse.net/plugins/PluginsOverview/#plugin-directories) in the ACME CSE documentation for details.

The plugin uses the function `getStorageUsage()` of the CSE's management support, which is available in ACME CSE versions after 2026.05.

## Configuration

All settings are optional. Add a `[plugin.StorageMonitor]` section to your `acme.ini` to change the defaults:

```ini
[plugin.StorageMonitor]
interval=60
warningPercent=10
warningMB=1024
criticalPercent=5
criticalMB=256
hysteresisPercent=2
```

| Setting | Description | Default |
|---------|-------------|---------|
| `interval` | Interval of the checks, in seconds. 0 disables the monitoring. | 60 |
| `warningPercent` | A volume is at the *warning* level when its free space is below this percentage of its size. 0 disables this threshold. | 10 |
| `warningMB` | A volume is at the *warning* level when its free space is below this number of MB. 0 disables this threshold. | 1024 |
| `criticalPercent` | Same as `warningPercent`, for the *critical* level. Must not be greater than `warningPercent`. | 5 |
| `criticalMB` | Same as `warningMB`, for the *critical* level. Must not be greater than `warningMB`. | 256 |
| `hysteresisPercent` | A volume only goes back to a lower level when its free space is above the threshold by at least this percentage of the volume's size. This prevents repeated events when the free space varies around a threshold. | 2 |

A level is reached when the free space is below the percent threshold **or** below the MB threshold of that level, whichever happens first.

## Usage

### Monitored directories

The plugin monitors the volumes of the directories that the CSE uses with its current configuration:

| Directory | Monitored when |
|-----------|----------------|
| Database | the database type is `tinydb` |
| Database backups | the database type is `tinydb` and backups are enabled (`[database]:backupCount` > 0) |
| Log files | file logging is enabled (`[logging]:enableFileLogging=true`) |
| Runtime directory (configuration file, configuration backups, exports) | always |

Directories on the same volume are monitored together, as one volume. A directory that does not exist yet is measured at its nearest existing parent directory. If the free space of a volume cannot be determined, the volume keeps its previous level.

### Levels and the `storageLevelChanged` event

Each volume has one of the levels `normal`, `warning`, or `critical`. The event `storageLevelChanged` is raised when the level of a volume changes. After the first check, it is also raised for each volume that is not at the `normal` level, so that listeners learn about a problem that already exists when the CSE starts. After a CSE reset, the levels are reported again in the same way.

The event's payload is a dictionary:

| Key | Description |
|-----|-------------|
| `seq` | Sequence number of the event, increasing with each event. Event handlers run in background threads, so a handler may receive events out of order. It can use this number to ignore events that are older than the last one it handled. |
| `level` | The new level of the volume. |
| `previousLevel` | The previous level of the volume, or `None` if this is the first check. |
| `highestLevel` | The highest level of all monitored volumes after this check. |
| `volume` | The volume: `mountPoint` (the volume's mount point, e.g. `/` or `C:\`), `directories` (a dictionary of directory names - `database`, `backup`, `log`, `runtime` - to their paths), and the sizes `total`, `used`, `free` in bytes, and `percentFree`. |
| `timestamp` | The UTC timestamp of the check. |

Each change is also written to the log: a warning for the *warning* level, an error for the *critical* level, and an info message when a volume returns to *normal*. These log messages also count in the CSE's statistics and raise the CSE's `logWarning` and `logError` events.

### Listening to the event

A plugin can handle the event like this:

```python
from acmecse.runtime.PluginSupport import Service, plugin, eventHandler, eventManager, onEvent, EventData

@eventHandler
@plugin(tags=['myPlugin'])
class MyPlugin(Service):

	@onEvent(eventManager.storageLevelChanged)	# type: ignore
	def onStorageLevelChanged(self, eventData: EventData) -> None:
		event = eventData.payload
		if event['level'] == 'critical':
			...
```

## Testing

`checkStorageMonitor.hurl` checks, via the CSE's management endpoint, that the plugin's background worker is running and that the CSE reports the free storage in its status. The management endpoint must be enabled (`[http]:enableManagementEndpoint=true`).

Shared values (host, port, release version, authorization) live in `hurl.vars`. Fill in your own `authorization` value there if needed, then run:

```
hurl --test --variables-file hurl.vars checkStorageMonitor.hurl
```

To see the event and the log messages without filling up a disk, set the thresholds above the current free space of the volume, e.g. `warningPercent=99` and `criticalPercent=98`, and restart the CSE.

## Notes

- Only the volumes of the CSE's own directories are monitored. With a PostgreSQL database, the database's storage is not monitored.
- The plugin only reports. To refuse requests while the storage is low, also install the [AdmissionControl](../AdmissionControl/) plugin, which listens to the `storageLevelChanged` event.
- This plugin was developed with the assistance of Claude (Anthropic).
