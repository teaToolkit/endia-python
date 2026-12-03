"""HTTP and WebSocket over a named pipe, as plain HTTP/1.1 without TLS.

httpx sends the requests through httpcore, whose connections open the pipe with ``_pipe.open_pipe`` in place of a TCP socket. The
exec WebSocket runs the websockets library's protocol, which only turns events into bytes and bytes into events, over a pipe
stream of its own. Every time limit reaches the pipe stream's ``read``, which raises ``TimeoutError`` when no byte arrives in
time.
"""

import ssl
import threading
from collections.abc import Iterable, Iterator
from typing import Any

import httpcore
import httpx
from websockets.client import ClientProtocol
from websockets.exceptions import ConnectionClosedOK, InvalidHandshake
from websockets.frames import Frame, Opcode
from websockets.http11 import Response
from websockets.protocol import Event, State
from websockets.uri import parse_uri

from . import _pipe

PIPE_BASE_URL = "http://localhost"
"""The address requests on the pipe are written to. The pipe decides where they go; the service reads only the path."""

_RECEIVE_BYTES = 65536


class PipeTransport(httpx.HTTPTransport):
	"""httpx's own transport, with connections that open the pipe instead of a TCP socket."""

	def __init__(self, path: str) -> None:
		# A plain client context, never used: the pipe carries plain HTTP, and httpx builds a context only for HTTPS.
		super().__init__(verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
		# httpx's transport takes no network backend of its own, so its connection pool is replaced by one that has the pipe's.
		# Its limits are httpx's defaults.
		self._pool = httpcore.ConnectionPool(
			max_connections=100, max_keepalive_connections=20, keepalive_expiry=5.0, network_backend=_PipeBackend(path)
		)


class _PipeBackend(httpcore.NetworkBackend):
	"""Opens the pipe wherever httpcore would open a TCP connection, whatever host and port the request names."""

	def __init__(self, path: str) -> None:
		self._path = path

	def connect_tcp(
		self,
		host: str,
		port: int,
		timeout: float | None = None,
		local_address: str | None = None,
		socket_options: Iterable[Any] | None = None,
	) -> httpcore.NetworkStream:
		try:
			return _PipeNetworkStream(_pipe.open_pipe(self._path, timeout))
		except TimeoutError as failed:
			raise httpcore.ConnectTimeout(str(failed)) from failed


class _PipeNetworkStream(httpcore.NetworkStream):
	"""A pipe stream as httpcore reads and writes a connection, with the pipe's failures as httpcore's exceptions."""

	def __init__(self, stream: _pipe.PipeStream) -> None:
		self._stream = stream

	def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
		try:
			return self._stream.read(max_bytes, timeout)
		except TimeoutError as failed:
			raise httpcore.ReadTimeout(str(failed)) from failed
		except OSError as failed:
			raise httpcore.ReadError(str(failed)) from failed

	def write(self, buffer: bytes, timeout: float | None = None) -> None:
		# A write on the pipe has no time limit: it waits until the service has room for the bytes, or closes the pipe.
		try:
			self._stream.write(buffer)
		except OSError as failed:
			raise httpcore.WriteError(str(failed)) from failed

	def close(self) -> None:
		self._stream.close()

	def get_extra_info(self, info: str) -> Any:
		# httpcore asks before it reuses an idle connection: one that is readable has been closed by the service.
		return self._stream.readable() if info == "is_readable" else None


class PipeWebSocket:
	"""A client WebSocket over a pipe stream: the messages the service sends, and the bytes the client sends.

	Iterating gives each whole message until the service closes the WebSocket, then ends; when the pipe ends without a closing
	handshake, or the service closes with an error code, iterating raises ``ConnectionClosedError``. ``send`` and ``close`` may be
	called from other threads while one thread iterates. Pings are answered; none are sent, because no proxy stands between the
	client and the service on the pipe.
	"""

	def __init__(self, stream: _pipe.PipeStream, protocol: ClientProtocol) -> None:
		self._stream = stream
		self._protocol = protocol
		self._lock = threading.Lock()
		self._closed_here = False
		self._early_events: list[Event] = []

	@classmethod
	def open(cls, path: str, route: str, timeout: float) -> "PipeWebSocket":
		"""Opens ``route`` as a WebSocket on the pipe at ``path``, allowing ``timeout`` seconds to open the pipe and to read the
		service's answer to the upgrade.

		Raises:
			InvalidStatus: The service refused the upgrade; the exception carries its answer.
			InvalidHandshake: The service's answer was not a WebSocket upgrade.
			TimeoutError: The pipe or the answer did not come in time.
			PipeUnavailableError: The pipe could not be opened.
			OSError: The pipe broke.
		"""
		stream = _pipe.open_pipe(path, timeout)
		try:
			protocol = ClientProtocol(parse_uri("ws://localhost" + route), max_size=None)
			protocol.send_request(protocol.connect())
			opened = cls(stream, protocol)
			opened._handshake(timeout)
		except BaseException:
			stream.close()
			raise
		return opened

	def __iter__(self) -> Iterator[str | bytes]:
		pieces: list[bytes] = []
		text = False
		events, self._early_events = self._early_events, []
		finished = False
		while True:
			for event in events:
				if not isinstance(event, Frame) or event.opcode not in (Opcode.TEXT, Opcode.BINARY, Opcode.CONT):
					continue
				if event.opcode is not Opcode.CONT:
					pieces = []
					text = event.opcode is Opcode.TEXT
				pieces.append(bytes(event.data))
				if event.fin:
					whole = b"".join(pieces)
					yield whole.decode() if text else whole
			if finished:
				break
			data = self._receive()
			with self._lock:
				if data:
					self._protocol.receive_data(data)
				else:
					self._protocol.receive_eof()
				events = self._protocol.events_received()
				self._send_pending()
				# Once both closing frames have passed, the WebSocket has ended, whether or not the service has closed the pipe yet.
				finished = not data or (self._protocol.close_rcvd is not None and self._protocol.close_sent is not None)
				if finished:
					self._protocol.receive_eof()
		if self._closed_here:
			return
		ended = self._protocol.close_exc
		if not isinstance(ended, ConnectionClosedOK):
			raise ended

	def send(self, message: bytes) -> None:
		"""Sends one binary message."""
		with self._lock:
			self._protocol.send_binary(message)
			self._send_pending()

	def close(self) -> None:
		"""Sends the closing frame when the WebSocket is open, then closes the pipe; an iteration in another thread then ends."""
		with self._lock:
			if self._closed_here:
				return
			self._closed_here = True
			try:
				if self._protocol.state is State.OPEN:
					self._protocol.send_close()
					self._send_pending()
			except OSError:
				pass
			finally:
				self._stream.close()

	def _handshake(self, timeout: float) -> None:
		while self._protocol.state is State.CONNECTING and self._protocol.handshake_exc is None:
			self._send_pending()
			data = self._stream.read(_RECEIVE_BYTES, timeout)
			if data:
				self._protocol.receive_data(data)
			else:
				self._protocol.receive_eof()
		if self._protocol.handshake_exc is not None:
			raise self._protocol.handshake_exc
		# The upgrade's answer is the first event; frames that arrived with it wait for the first iteration.
		events = self._protocol.events_received()
		if not events or not isinstance(events[0], Response):
			raise InvalidHandshake("The service did not answer the upgrade.")
		self._early_events = events[1:]

	def _receive(self) -> bytes:
		try:
			return self._stream.read(_RECEIVE_BYTES, None)
		except OSError:
			# The pipe broke, or close() closed it from another thread: either way no more bytes will come.
			return b""

	def _send_pending(self) -> None:
		for data in self._protocol.data_to_send():
			# The protocol gives an empty piece to ask the client to close only its sending half. A pipe has no such half-close, so
			# the client skips the piece.
			if data:
				self._stream.write(data)
