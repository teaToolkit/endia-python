"""The client of the EastIndia API, from which a caller reaches every route group."""

from __future__ import annotations

import os
from collections.abc import Mapping
from types import TracebackType

from . import _wire
from ._connection import Connection, ConnectionSettings, PipeEndpoint, TlsEndpoint, tls_context
from ._environment import PipeAddress, choose, parse_address
from .archives import ArchivesClient
from .bases import BasesClient
from .desktop import DesktopClient
from .execs import ExecsClient
from .fleets import FleetsClient
from .images import ImagesClient
from .machines import MachinesClient
from .operations import OperationsClient
from .processes import ProcessesClient
from .stats import StatsClient
from .system import SystemClient, SystemInfo, VersionInfo
from .volumes import VolumesClient

DEFAULT_REQUEST_TIMEOUT = 100.0
"""The seconds a request may take to connect, and to deliver each read of its answer, where a time limit applies."""

DEFAULT_REQUEST_RETRIES = 2
"""How many times a changing request is sent again after its connection failed before any reply, as the CLI's default."""

DEFAULT_RETRY_DELAY = 1.0
"""The seconds between those attempts, as the CLI's default."""

LOCAL_MACHINE = "local"
"""The name of the one machine that ``EastIndiaClient.local()`` reaches: the machine the caller runs in."""

LOCAL_PIPE = "eastindia_guest"
"""The named pipe on which the EastIndia guest service, inside each machine, answers the API: ``\\\\.\\pipe\\eastindia_guest``."""


class EastIndiaClient:
	"""A client of one EastIndia service, as one caller.

	A client made with the constructor sends every request over mutual TLS: it presents the caller's certificate, and accepts the
	server only when its certificate chains to EastIndia's own authority, ``ca.pem``, and names the address. A client made with
	``local()`` sends plain HTTP through a named pipe on this computer instead, and Windows checks the caller when the pipe is
	opened. The route groups are the same either way, and are attributes:
	``images``, ``bases``, ``operations``, ``fleets``, ``machines``, ``volumes``, ``execs``, ``archives``, ``processes``,
	``desktop``, ``stats`` and ``system``. A client is used from one thread at a time; close it, or use it in a ``with`` block,
	to close its connections.
	"""

	def __init__(
		self,
		host: str,
		*,
		ca_file: str | os.PathLike[str],
		cert_file: str | os.PathLike[str],
		key_file: str | os.PathLike[str],
		request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
		request_retries: int = DEFAULT_REQUEST_RETRIES,
		retry_delay: float = DEFAULT_RETRY_DELAY,
	) -> None:
		"""Connects to a service.

		Args:
			host: The service's address, ``tcp://<host>:<port>`` as the CLI writes it, or ``https://<host>:<port>``. A named pipe is
				reached with ``local()`` instead.
			ca_file: EastIndia's authority, ``ca.pem``, which the server's certificate must chain to.
			cert_file: The caller's client certificate, ``cert.pem``.
			key_file: The client certificate's unencrypted private key, ``key.pem``.
			request_timeout: The seconds a request may take to connect, and to deliver each read of its answer. It does not apply to
				uploads, streamed answers, waits that the service answers only when they end, and requests sent once.
			request_retries: How many times a changing request is sent again, with the same ``Idempotency-Key``, after its
				connection failed before any reply.
			retry_delay: The seconds between those attempts.

		Raises:
			ValueError: The address is not over TCP.
			FileNotFoundError: A certificate file does not exist.
			ssl.SSLError: A file does not hold a certificate, or the key does not belong to the certificate.
		"""
		address = parse_address(host)
		if isinstance(address, PipeAddress):
			raise ValueError(
				f"The address '{host}' is a named pipe, which needs no certificate; connect with EastIndiaClient.local('{address.name}')."
			)
		endpoint = TlsEndpoint(
			host=address.host,
			port=address.port,
			tls=tls_context(os.fspath(ca_file), os.fspath(cert_file), os.fspath(key_file)),
		)
		self._attach(
			ConnectionSettings(endpoint=endpoint, request_timeout=request_timeout, request_retries=request_retries, retry_delay=retry_delay)
		)

	@classmethod
	def local(
		cls,
		pipe: str = LOCAL_PIPE,
		*,
		request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
		request_retries: int = DEFAULT_REQUEST_RETRIES,
		retry_delay: float = DEFAULT_RETRY_DELAY,
	) -> EastIndiaClient:
		"""Connects through a named pipe on this computer, by default to the EastIndia guest service of the machine the caller runs
		in, which names that machine ``LOCAL_MACHINE``, ``"local"``.

		The pipe carries plain HTTP with no certificate, because Windows checks the caller when the pipe is opened. Nothing is
		opened until the first request. When the pipe does not exist, Windows refuses the caller, or the computer does not run
		Windows, that request raises ``EastIndiaConnectionError`` whose message says which, and what to do.

		Args:
			pipe: The pipe's name, the part of its path after ``\\\\.\\pipe\\``.
			request_timeout: The seconds a request may take to open the pipe, and to deliver each read of its answer, with the same
				exceptions as the constructor's.
			request_retries: How many times a changing request is sent again, with the same ``Idempotency-Key``, after its
				connection failed before any reply.
			retry_delay: The seconds between those attempts.

		Raises:
			ValueError: The pipe's name is empty or holds a ``/`` or a ``\\``.
		"""
		if not pipe or "/" in pipe or "\\" in pipe:
			raise ValueError(f"Expected the name of a named pipe, such as {LOCAL_PIPE}; found '{pipe}'.")
		client = cls.__new__(cls)
		client._attach(
			ConnectionSettings(
				endpoint=PipeEndpoint(name=pipe),
				request_timeout=request_timeout,
				request_retries=request_retries,
				retry_delay=retry_delay,
			)
		)
		return client

	def _attach(self, settings: ConnectionSettings) -> None:
		self._connection = Connection(settings)
		self.operations = OperationsClient(self._connection)
		"""Operations: list, inspect, logs, cancel and wait."""
		self.images = ImagesClient(self._connection, self.operations)
		"""Images: build, list, inspect, tag and remove."""
		self.bases = BasesClient(self._connection, self.operations)
		"""Bases: import a disk and prepare from a Windows installation disc."""
		self.fleets = FleetsClient(self._connection, self.operations)
		"""Fleets: up and its dry run, down, stop, start, restart, list, inspect and logs."""
		self.machines = MachinesClient(self._connection, self.operations)
		"""Machines: list, inspect, logs, start, stop and restart."""
		self.volumes = VolumesClient(self._connection)
		"""Named volumes: list, inspect and remove."""
		self.execs = ExecsClient(self._connection)
		"""Programs run in a machine, attached or detached."""
		self.archives = ArchivesClient(self._connection)
		"""Copies into and out of a machine."""
		self.processes = ProcessesClient(self._connection)
		"""A machine's processes: list, inspect, wait, stop and logs."""
		self.desktop = DesktopClient(self._connection)
		"""A machine's desktop: launch, screenshot, inspect, wait, invoke, click, set values, keys, pointer, windows, tray and
		elevation prompts."""
		self.stats = StatsClient(self._connection)
		"""Readings of a machine or the host."""
		self.system = SystemClient(self._connection, self.operations)
		"""Disk usage, prune and the service's snapshot of the system."""

	@classmethod
	def from_env(cls, environment: Mapping[str, str] | None = None, *, request_timeout: float = DEFAULT_REQUEST_TIMEOUT) -> EastIndiaClient:
		"""Connects where the ``endia`` CLI would, as ``docker.from_env()`` connects where ``docker`` would.

		``EASTINDIA_HOST`` names the address, with the certificate files in the folder ``EASTINDIA_CERT_PATH`` names. Without it,
		the CLI's context is used: ``EASTINDIA_CONTEXT``, else the current context of the CLI's configuration folder, else the
		built-in context ``default``. The configuration folder is ``EASTINDIA_CONFIG``, else ``.eastindia`` in the user's home
		folder; its ``config.json`` also gives the retries. An address of a named pipe, ``npipe:////./pipe/<name>``, connects
		through that pipe as ``local()`` does, and needs no certificate files.

		Args:
			environment: The variables to read; None reads the process's own.

		Raises:
			ValueError: The configuration is invalid, the context does not exist, or its address has neither a TCP address's form
				nor a named pipe's on this computer.
			FileNotFoundError: A certificate file does not exist.
		"""
		target = choose(os.environ if environment is None else environment)
		address = target.address
		if isinstance(address, PipeAddress):
			return cls.local(
				address.name, request_timeout=request_timeout, request_retries=target.request_retries, retry_delay=target.retry_delay
			)
		return cls(
			f"tcp://{address.host}:{address.port}",
			ca_file=target.ca_file,
			cert_file=target.cert_file,
			key_file=target.key_file,
			request_timeout=request_timeout,
			request_retries=target.request_retries,
			retry_delay=target.retry_delay,
		)

	@property
	def address(self) -> str:
		"""The service's host and port, or the path of the named pipe."""
		return self._connection.settings.address

	def version(self) -> VersionInfo:
		"""Reads the service's version: ``endia version``."""
		return _wire.read(self._connection.read("/v1/version"), VersionInfo)

	def info(self) -> SystemInfo:
		"""Reads the host's description, the configuration in effect and what needs attention: ``endia info``."""
		return _wire.read(self._connection.read("/v1/info"), SystemInfo)

	def close(self) -> None:
		"""Closes the client's connections."""
		self._connection.close()

	def __enter__(self) -> EastIndiaClient:
		return self

	def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
		self.close()
