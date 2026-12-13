#
#	StorageMonitor.py
#
#	(c) 2026 by Andreas Kraft
#	License: BSD 3-Clause License. See the LICENSE file for further details.
#
"""	Monitor the free space of the volumes that hold the CSE's directories, and raise an event
	when the storage level of a volume changes.
"""

from __future__ import annotations
from typing import TYPE_CHECKING, Optional
from threading import Lock

from acmecse.runtime.PluginSupport import Service, plugin, requires, configure, validate, start, stop, restart, PluginConfigurationError
from acmecse.runtime.PluginSupport import eventManager
from acmecse.runtime.Configuration import Configuration
from acmecse.runtime.Logging import Logging as L
from acmecse.helpers.BackgroundWorker import BackgroundWorkerPool
from acmecse.helpers.TextTools import toHumanSize
from acmecse.etc.DateUtils import utcTime
from acmecse.etc.Types import JSON

if TYPE_CHECKING:
	from acmecse.runtime.Management import ManagementSupport


NORMAL = 'normal'
""" Storage level: enough free space. """
WARNING = 'warning'
""" Storage level: free space is below the warning threshold. """
CRITICAL = 'critical'
""" Storage level: free space is below the critical threshold. """

_levelOrder = { NORMAL: 0, WARNING: 1, CRITICAL: 2 }
""" Order of the storage levels, used to compare them. """

_MB = 1024 * 1024
""" One megabyte in bytes. """


@requires(managementSupport='acmecse.runtime.Management')
@plugin(tags=['storageMonitor'])
class StorageMonitor(Service):
	"""	Monitor the free space of the volumes that hold the CSE's directories (database, database backups,
		log files, and the runtime directory), and raise the event *storageLevelChanged* when the storage level of a volume changes.

		The plugin checks the volumes periodically. Each volume has one of the storage levels *normal*,
		*warning*, or *critical*. A volume reaches a level when its free space is below the percent threshold
		**or** below the MB threshold of that level. A level is only left downwards again when the free space
		has risen above the threshold by at least *hysteresisPercent* of the volume's size. This prevents
		repeated events when the free space varies around a threshold.

		The plugin can be configured via the *acme.ini* configuration file:

			::

			[plugin.StorageMonitor]
			interval=60
			warningPercent=10
			warningMB=1024
			criticalPercent=5
			criticalMB=256
			hysteresisPercent=2

		A threshold of 0 disables that threshold. An interval of 0 disables the monitoring.

		The event *storageLevelChanged* is raised when the level of a volume changes, and also after the
		first check for each volume that is not at the *normal* level. The event's payload is a dictionary:

			- *seq*: Sequence number of the event, increasing with each event. Event handlers run in background
			  threads, so handlers may receive events out of order. A handler can use this number to ignore
			  events that are older than the last one it handled.
			- *level*: The new level of the volume: *normal*, *warning*, or *critical*.
			- *previousLevel*: The previous level of the volume, or None if this is the first check.
			- *highestLevel*: The highest level of all monitored volumes after this check.
			- *volume*: The volume's entry, as returned by `ManagementSupport.getStorageUsage()`: the mount point and the directories
			  on the volume, and the sizes in bytes.
			- *timestamp*: The UTC timestamp of the check.
	"""

	managementSupport: ManagementSupport = None		# type: ignore[assignment]
	""" Injected ManagementSupport instance. """

	_configSection = 'plugin.StorageMonitor'
	""" Configuration section for the StorageMonitor plugin. """

	_workerName = 'storageMonitor'
	""" Name of the background worker. """

	_eventName = 'storageLevelChanged'
	""" Name of the event that is raised when the storage level of a volume changes. """


	@configure
	def configure(self, config: Configuration) -> None:
		""" Read the configuration for the StorageMonitor plugin.

			Args:
				config: The configuration object.
		"""
		parser = config.configParser
		self.interval = parser.getfloat(self._configSection, 'interval', fallback=60.0)
		self.warningPercent = parser.getfloat(self._configSection, 'warningPercent', fallback=10.0)
		self.warningMB = parser.getfloat(self._configSection, 'warningMB', fallback=1024.0)
		self.criticalPercent = parser.getfloat(self._configSection, 'criticalPercent', fallback=5.0)
		self.criticalMB = parser.getfloat(self._configSection, 'criticalMB', fallback=256.0)
		self.hysteresisPercent = parser.getfloat(self._configSection, 'hysteresisPercent', fallback=2.0)


	@validate
	def validate(self, config: Configuration) -> None:
		""" Validate the configuration for the StorageMonitor plugin.

			Args:
				config: The configuration object.

			Raises:
				PluginConfigurationError: If a configuration value is invalid.
		"""
		def _error(msg: str) -> PluginConfigurationError:
			return PluginConfigurationError(f'[{self._configSection}]: {msg}')

		if self.interval < 0:
			raise _error('interval must be >= 0')
		for name in ('warningPercent', 'criticalPercent', 'hysteresisPercent'):
			if not 0.0 <= getattr(self, name) <= 100.0:
				raise _error(f'{name} must be between 0 and 100')
		for name in ('warningMB', 'criticalMB'):
			if getattr(self, name) < 0:
				raise _error(f'{name} must be >= 0')
		if self.warningPercent > 0 and self.criticalPercent > self.warningPercent:
			raise _error('criticalPercent must be <= warningPercent')
		if self.warningMB > 0 and self.criticalMB > self.warningMB:
			raise _error('criticalMB must be <= warningMB')


	@start
	def start(self) -> None:
		""" Start the StorageMonitor plugin. This registers the event and starts the background worker.
		"""
		self._lock = Lock()
		""" Lock for the volume levels and the sequence number. """

		self._levels: dict[str, str] = {}
		""" The current level of each volume, by volume key. """

		self._seq = 0
		""" The sequence number of the last raised event. """

		eventManager.addEvent(self._eventName)

		if self.interval == 0:
			L.isInfo and L.log('StorageMonitor: monitoring is disabled (interval=0)')
			return
		L.isDebug and L.logDebug(f'StorageMonitor: checking the storage every {self.interval} seconds')
		BackgroundWorkerPool.newWorker(self.interval, self._checkWorker, self._workerName).start()


	@stop
	def stop(self) -> bool:
		""" Stop the StorageMonitor plugin. This stops the background worker.

			Return:
				Always True.
		"""
		BackgroundWorkerPool.stopWorkers(self._workerName)
		return True


	@restart
	def restart(self) -> None:
		""" Reset the stored levels when the CSE is reset, so that the levels are reported again
			with the next check.
		"""
		with self._lock:
			self._levels.clear()


	def _checkWorker(self) -> bool:
		""" Background worker that checks the storage.

			Return:
				Always True, so that the worker continues even if a check failed.
		"""
		try:
			self.checkStorage()
		except Exception as e:
			L.logErr(f'StorageMonitor: error checking the storage: {e}', exc=e)
		return True


	def checkStorage(self) -> None:
		""" Check the free space of all volumes, update their levels, and raise an event for each volume
			whose level has changed.
		"""
		volumes = self.managementSupport.getStorageUsage()
		changes: list[tuple[str, Optional[str], JSON]] = []	# (new level, previous level, volume)

		with self._lock:
			for volume in volumes:
				if 'error' in volume:
					# Keep the previous level if the usage cannot be determined
					continue
				key = ','.join(sorted(volume['directories']))
				previous = self._levels.get(key)
				level = self._levelFor(volume, previous)
				if level != previous:
					self._levels[key] = level
					if previous is not None or level != NORMAL:
						changes.append((level, previous, volume))

			if not changes:
				return

			highestLevel = max(self._levels.values(), key=lambda l: _levelOrder[l], default=NORMAL)
			timestamp = utcTime()
			events: list[JSON] = []
			for level, previous, volume in changes:
				self._seq += 1
				events.append({
					'seq': self._seq,
					'level': level,
					'previousLevel': previous,
					'highestLevel': highestLevel,
					'volume': volume,
					'timestamp': timestamp,
				})

		# Log and raise the events outside of the lock
		for event in events:
			self._logChange(event)
			getattr(eventManager, self._eventName)(event)


	def _levelFor(self, volume: JSON, previous: Optional[str]) -> str:
		""" Determine the level of a volume, taking the hysteresis into account.

			Args:
				volume: The volume's entry from `ManagementSupport.getStorageUsage()`.
				previous: The previous level of the volume, or None if there is none.

			Return:
				The new level of the volume.
		"""
		level = self._levelWithMargin(volume, 0)
		if previous is None or _levelOrder[level] >= _levelOrder[previous]:
			# A higher level is reached immediately
			return level

		# A lower level is only reached when the free space is above the threshold plus the margin.
		# The result is never higher than the previous level.
		margin = volume['total'] * self.hysteresisPercent / 100.0
		withMargin = self._levelWithMargin(volume, margin)
		return min(withMargin, previous, key=lambda l: _levelOrder[l])


	def _levelWithMargin(self, volume: JSON, margin: float) -> str:
		""" Determine the level of a volume, with the thresholds raised by a margin.

			Args:
				volume: The volume's entry from `ManagementSupport.getStorageUsage()`.
				margin: The margin in bytes that is added to each threshold.

			Return:
				The level of the volume.
		"""
		free = volume['free']
		total = volume['total']

		def _below(percent: float, mb: float) -> bool:
			return (percent > 0 and free < total * percent / 100.0 + margin) or \
				   (mb > 0 and free < mb * _MB + margin)

		if _below(self.criticalPercent, self.criticalMB):
			return CRITICAL
		if _below(self.warningPercent, self.warningMB):
			return WARNING
		return NORMAL


	def _logChange(self, event: JSON) -> None:
		""" Log a level change of a volume.

			Args:
				event: The event payload.
		"""
		volume = event['volume']
		msg = f'StorageMonitor: storage level of {volume.get("mountPoint", "volume")} ({", ".join(sorted(volume["directories"]))}) is {event["level"]}: {toHumanSize(volume["free"])} ({volume["percentFree"]:.1f}%) free'
		match event['level']:
			case 'critical':
				L.logErr(msg, showStackTrace=False)
			case 'warning':
				L.isWarn and L.logWarn(msg)
			case _:
				L.isInfo and L.log(msg)
