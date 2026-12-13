#
#	AdmissionControl.py
#
#	(c) 2026 by Andreas Kraft
#	License: BSD 3-Clause License. See the LICENSE file for further details.
#
"""	Refuse requests while the CSE's system state is critical, e.g. while the storage is running low.
"""

from __future__ import annotations
from typing import TYPE_CHECKING, Optional
from dataclasses import dataclass, field
from threading import Lock

from acmecse.runtime.PluginSupport import Interceptor, plugin, requires, configure, validate, start, restart
from acmecse.runtime.PluginSupport import intercept, Phase, Operation, ResourceTypes, CSERequest, PluginConfigurationError
from acmecse.runtime.PluginSupport import eventHandler, eventManager, onEvent, EventData
from acmecse.runtime.Configuration import Configuration
from acmecse.runtime.Logging import Logging as L
from acmecse.etc.ResponseStatusCodes import INTERNAL_SERVER_ERROR
from acmecse.helpers.TextTools import simpleMatch

if TYPE_CHECKING:
	from plugins.StorageMonitor import StorageMonitor	# type: ignore[import-not-found]


_levelOrder = { 'normal': 0, 'warning': 1, 'critical': 2 }
""" Order of the levels, used to compare them. """

_operations = { 'create': Operation.CREATE, 'update': Operation.UPDATE, 'notify': Operation.NOTIFY }
""" The operations that can be refused, by their configuration names. """

_sourceNames = ( 'storage', )
""" The names of the supported sources. Each source has its own configuration section. """


@dataclass(eq=False)
class Source:
	"""	Configuration and state of a source.
	"""
	name: str
	""" The name of the source, e.g. "storage". """

	enable: bool = True
	""" Whether the source is enabled. Updates of a disabled source are ignored. """

	blockAt: str = 'critical'
	""" The level at which the source refuses requests: "warning" or "critical". """

	operations: set[Operation] = field(default_factory=lambda: { Operation.CREATE })
	""" The operations that are refused. """

	resourceTypes: set[ResourceTypes] = field(default_factory=set)
	""" The resource types for which CREATE requests are refused. Empty means all. """

	level: str = 'normal'
	""" The current level of the source. """

	seq: int = -1
	""" The sequence number of the last accepted update. """

	refused: int = 0
	""" The number of requests that were refused because of this source since it started blocking. """


	def isBlocking(self) -> bool:
		"""	Check whether the source currently refuses requests.

			Return:
				True if the source is enabled and its level has reached *blockAt*.
		"""
		return self.enable and _levelOrder[self.level] >= _levelOrder[self.blockAt]


	def matches(self, request: CSERequest) -> bool:
		"""	Check whether the source's rules apply to a request.

			Args:
				request: The request.

			Return:
				True if the request's operation, and for CREATE requests its resource type, are refused by this source.
		"""
		if request.op not in self.operations:
			return False
		if request.op == Operation.CREATE and self.resourceTypes and request.ty not in self.resourceTypes:
			return False
		return True


	def operationNames(self) -> str:
		""" Format the refused operations, e.g. "create, update".

			Return:
				The operation names.
		"""
		return ', '.join(name for name, op in _operations.items() if op in self.operations)


@eventHandler
@requires(storageMonitor='plugins.StorageMonitor', required=False)
@plugin(tags=['admissionControl', 'interceptor'])
class AdmissionControl(Interceptor):
	"""	Refuse requests while the CSE's system state is critical.

		The plugin collects the levels (*normal*, *warning*, or *critical*) of one or more sources. Each source
		has its own rules: the level at which it refuses requests, and which requests it refuses. A request is
		refused if at least one source has reached its level and its rules apply to the request.
		Currently the only source is *storage*, reported by the *StorageMonitor* plugin with the event
		*storageLevelChanged*.

		Refused requests are answered with the response status code 5000 (INTERNAL_SERVER_ERROR) and a
		debug message that names the reason. RETRIEVE and DELETE requests are never refused, so that data
		can still be read and space can be freed.

		The plugin is an interceptor for the request pre-processing phase. It only sees requests that are
		processed by the CSE's dispatcher, i.e. requests from AEs and other CSEs, but not internal writes
		(e.g. from CSE services, statistics, logging, or database backups), and not requests to the
		management interface.

		The plugin can be configured via the *acme.ini* configuration file. The general settings are in
		the plugin's section, and the rules of each source are in a subsection named after the source:

			::

			[plugin.AdmissionControl]
			exemptOriginators=

			[plugin.AdmissionControl.storage]
			enable=true
			blockAt=critical
			operations=create
			resourceTypes=
	"""

	storageMonitor: Optional[StorageMonitor] = None
	""" Injected StorageMonitor instance. Only used to check that the plugin is installed. """

	_configSection = 'plugin.AdmissionControl'
	""" Configuration section for the AdmissionControl plugin. The sources' sections are subsections of it. """


	def __init__(self) -> None:
		"""	Initialize the plugin's state.
		"""
		super().__init__()

		self._lock = Lock()
		""" Lock for the sources' state. """

		self._sources: dict[str, Source] = {}
		""" The sources, by name. Set up during the validation of the configuration. """

		self._blockingSources: tuple[Source, ...] = ()
		""" The sources that currently refuse requests. A tuple, so that the interceptor can read it
			without a lock. """


	@configure
	def configure(self, config: Configuration) -> None:
		""" Read the configuration for the AdmissionControl plugin.

			Args:
				config: The configuration object.
		"""
		self._parser = config.configParser

		def _list(section: str, key: str, fallback: list[str]) -> list[str]:
			# Ignore empty entries, e.g. from a trailing comma
			return [ v for v in self._parser.getlist(section, key, fallback=fallback) if v ]	# type: ignore[attr-defined]

		self.exemptOriginators = _list(self._configSection, 'exemptOriginators', [])

		# Read the raw values of each source. They are converted and validated in validate().
		self._cfgSources: dict[str, dict] = {}
		for name in _sourceNames:
			section = f'{self._configSection}.{name}'
			self._cfgSources[name] = {
				'enable': self._parser.get(section, 'enable', fallback='true'),
				'blockAt': self._parser.get(section, 'blockAt', fallback='critical'),
				'operations': _list(section, 'operations', ['create']),
				'resourceTypes': _list(section, 'resourceTypes', []),
			}


	@validate
	def validate(self, config: Configuration) -> None:
		""" Validate the configuration for the AdmissionControl plugin, and set up the sources.

			Args:
				config: The configuration object.

			Raises:
				PluginConfigurationError: If a configuration value is invalid.
		"""
		sources: dict[str, Source] = {}
		for name, cfg in self._cfgSources.items():
			section = f'{self._configSection}.{name}'

			def _error(msg: str) -> PluginConfigurationError:
				return PluginConfigurationError(f'[{section}]: {msg}')

			source = Source(name=name)

			# enable
			enable = cfg['enable'].strip().lower()
			if enable not in self._parser.BOOLEAN_STATES:
				raise _error(f'enable must be a boolean value, not "{cfg["enable"]}"')
			source.enable = self._parser.BOOLEAN_STATES[enable]

			# blockAt
			source.blockAt = cfg['blockAt'].strip().lower()
			if source.blockAt not in ('warning', 'critical'):
				raise _error(f'blockAt must be "warning" or "critical", not "{cfg["blockAt"]}"')

			# operations
			source.operations = set()
			for opName in cfg['operations']:
				if (op := _operations.get(opName.strip().lower())) is None:
					raise _error(f'unknown or not allowed operation in operations: "{opName}". Allowed are: {", ".join(_operations)}')
				source.operations.add(op)

			# resourceTypes: enum names (e.g. "cin") or numbers
			for tyName in cfg['resourceTypes']:
				tyName = tyName.strip()
				try:
					source.resourceTypes.add(ResourceTypes(int(tyName)) if tyName.lstrip('-').isdigit() else ResourceTypes[tyName.upper()])
				except (KeyError, ValueError):
					raise _error(f'unknown resource type in resourceTypes: "{tyName}"')

			sources[name] = source

		# Warn about subsections for unknown sources, e.g. because of a typo
		for section in self._parser.sections():
			if section.startswith(f'{self._configSection}.') and section[len(self._configSection) + 1:] not in sources:
				L.isWarn and L.logWarn(f'AdmissionControl: unknown source in configuration section [{section}]. Known sources are: {", ".join(_sourceNames)}')

		with self._lock:
			self._sources = sources
			self._blockingSources = ()


	@start
	def start(self) -> None:
		""" Start the AdmissionControl plugin.
		"""
		for source in self._sources.values():
			if not source.enable:
				L.isDebug and L.logDebug(f'AdmissionControl: source "{source.name}" is disabled')
				continue
			L.isDebug and L.logDebug(f'AdmissionControl: source "{source.name}" refuses {source.operationNames()} requests at level "{source.blockAt}"')

		if self._sources['storage'].enable and not self.storageMonitor:
			L.isWarn and L.logWarn('AdmissionControl: the StorageMonitor plugin is not installed. Requests are not refused because of low storage.')


	@restart
	def restart(self) -> None:
		""" Reset the sources' levels when the CSE is reset. The sources report their levels again afterwards.
		"""
		with self._lock:
			for source in self._sources.values():
				source.level = 'normal'
				source.seq = -1
			self._updateBlocking()


	#
	#	Sources
	#

	@onEvent(eventManager.storageLevelChanged)	# type: ignore[attr-defined]
	def onStorageLevelChanged(self, eventData: EventData) -> None:
		""" Handle the *storageLevelChanged* event of the StorageMonitor plugin.

			Args:
				eventData: The event data. The payload is a dictionary, see the StorageMonitor plugin.
		"""
		if not isinstance(payload := eventData.payload, dict):
			L.isDebug and L.logDebug(f'AdmissionControl: ignoring storageLevelChanged event with invalid payload: {payload}')
			return
		self.updateSource('storage', payload.get('highestLevel'), payload.get('seq'))


	def updateSource(self, name: str, level: Optional[str], seq: Optional[int]) -> None:
		""" Update the level of a source.

			Event handlers run in background threads, so events may arrive out of order. An update
			with a sequence number that is not higher than the last one of the same source is ignored.

			Args:
				name: The name of the source, e.g. "storage".
				level: The new level of the source: "normal", "warning", or "critical".
				seq: The sequence number of the update.
		"""
		if level not in _levelOrder or not isinstance(seq, int):
			L.isDebug and L.logDebug(f'AdmissionControl: ignoring invalid update for source "{name}": level={level}, seq={seq}')
			return
		with self._lock:
			if (source := self._sources.get(name)) is None or not source.enable:
				L.isDebug and L.logDebug(f'AdmissionControl: ignoring update for unknown or disabled source "{name}"')
				return
			if seq <= source.seq:
				L.isDebug and L.logDebug(f'AdmissionControl: ignoring outdated update for source "{name}" (seq {seq} <= {source.seq})')
				return
			source.level = level
			source.seq = seq
			self._updateBlocking()


	def _updateBlocking(self) -> None:
		""" Determine the sources that refuse requests, and log when a source starts or stops refusing requests.
			Must be called with the lock held.
		"""
		blocking = tuple(source for source in self._sources.values() if source.isBlocking())
		for source in self._sources.values():
			wasBlocking = source in self._blockingSources
			if source in blocking and not wasBlocking:
				source.refused = 0
				L.isWarn and L.logWarn(f'AdmissionControl: refusing {source.operationNames()} requests ({source.name}: {source.level})')
			elif source not in blocking and wasBlocking:
				L.isInfo and L.log(f'AdmissionControl: {source.name} is {source.level}, no longer refusing {source.operationNames()} requests ({source.refused} requests refused)')
		self._blockingSources = blocking


	#
	#	Interceptor
	#

	@intercept(Phase.REQUEST_PRE_PROCESSING, Operation.ALL, ResourceTypes.ALL, priority=20)
	def checkAdmission(self, request: CSERequest) -> None:
		""" Refuse a request if a source refuses it.

			This runs after the CSE's own pre-processing interceptor (priority 10), so that a request with
			a delayed execution is checked when it is executed.

			Args:
				request: The incoming request.

			Raises:
				INTERNAL_SERVER_ERROR: If the request is refused.
		"""
		if not (blocking := self._blockingSources):	# Fast path: no source refuses requests
			return
		if not (matching := [ source for source in blocking if source.matches(request) ]):
			return
		if self.exemptOriginators and request.originator and simpleMatch(request.originator, self.exemptOriginators):
			return

		for source in matching:
			source.refused += 1
		reason = ', '.join(f'{source.name}: {source.level}' for source in matching)
		raise INTERNAL_SERVER_ERROR(L.logDebug(f'request refused by admission control ({reason})'))
