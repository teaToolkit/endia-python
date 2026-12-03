"""Fixtures shared by the unit tests: test authorities, the fake service, and a client connected to it, over mutual TLS or
through a stand-in for the named pipe.
"""

import contextlib
import os
import select
import socket
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fake_service import Authority, ExtendedKeyUsageOID, FakeService, FakeServiceThread, server_tls

from endia import EastIndiaClient, _pipe

_PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


@dataclass(frozen=True)
class Certificates:
	"""EastIndia's test authority with a client certificate it signed, and a second authority that EastIndia does not trust."""

	eastindia: Authority
	client: tuple[Path, Path]
	stranger: Authority
	stranger_client: tuple[Path, Path]


@pytest.fixture(scope="session")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> Certificates:
	folder = tmp_path_factory.mktemp("certificates")
	eastindia = Authority.create(folder / "eastindia", "EastIndia test authority")
	stranger = Authority.create(folder / "stranger", "Another authority")
	return Certificates(
		eastindia=eastindia,
		client=eastindia.issue("client", ExtendedKeyUsageOID.CLIENT_AUTH),
		stranger=stranger,
		stranger_client=stranger.issue("stranger-client", ExtendedKeyUsageOID.CLIENT_AUTH),
	)


@pytest.fixture(scope="session")
def running_service(certificates: Certificates) -> Iterator[FakeService]:
	server_certificate, server_key = certificates.eastindia.issue("server", ExtendedKeyUsageOID.SERVER_AUTH, address="127.0.0.1")
	thread = FakeServiceThread(server_tls(certificates.eastindia, server_certificate, server_key))
	service = thread.start()
	yield service
	thread.stop()


@pytest.fixture
def service(running_service: FakeService) -> FakeService:
	"""The fake service with no routes and no recorded requests, so that each test supplies its own."""
	running_service.routes.clear()
	running_service.requests.clear()
	return running_service


@pytest.fixture
def no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
	"""The fake service listens on this computer, which no proxy reaches."""
	for variable in _PROXY_VARIABLES:
		monkeypatch.delenv(variable, raising=False)


@pytest.fixture
def client(service: FakeService, certificates: Certificates, no_proxy: None) -> Iterator[EastIndiaClient]:
	cert_file, key_file = certificates.client
	with EastIndiaClient(
		f"tcp://127.0.0.1:{service.port}",
		ca_file=certificates.eastindia.ca_file,
		cert_file=cert_file,
		key_file=key_file,
		retry_delay=0.01,
	) as connected:
		yield connected


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
	"""Skips the live tests unless EASTINDIA_LIVE=1, because they drive the real service on the owner's PC."""
	if os.environ.get("EASTINDIA_LIVE") == "1":
		return
	skip = pytest.mark.skip(reason="a live test; set EASTINDIA_LIVE=1 to run it against the service")
	for item in items:
		if "live" in item.keywords:
			item.add_marker(skip)


class SocketStream:
	"""A connected socket as a pipe stream: what the tests put where Windows would give the named pipe."""

	def __init__(self, connected: socket.socket) -> None:
		self._socket = connected

	def read(self, max_bytes: int, timeout: float | None) -> bytes:
		self._socket.settimeout(timeout)
		return self._socket.recv(max_bytes)

	def write(self, data: bytes) -> None:
		self._socket.settimeout(None)
		self._socket.sendall(data)

	def readable(self) -> bool:
		return bool(select.select([self._socket], [], [], 0)[0])

	def close(self) -> None:
		# Shutting the socket down first ends a recv waiting in another thread, as closing the pipe ends a waiting read.
		with contextlib.suppress(OSError):
			self._socket.shutdown(socket.SHUT_RDWR)
		self._socket.close()


@dataclass
class PipeStandIn:
	"""Takes the place of ``endia._pipe.open_pipe``: each opening of a pipe calls ``connect`` and is recorded by its path."""

	connect: Callable[[], _pipe.PipeStream]
	opened: list[str] = field(default_factory=list)

	def open_pipe(self, path: str, timeout: float | None) -> _pipe.PipeStream:
		self.opened.append(path)
		return self.connect()


@pytest.fixture(scope="session")
def running_local_service() -> Iterator[FakeService]:
	"""The fake service speaking plain HTTP, as the guest service does on its pipe."""
	thread = FakeServiceThread(None)
	service = thread.start()
	yield service
	thread.stop()


@pytest.fixture
def local_service(running_local_service: FakeService) -> FakeService:
	"""The plain-HTTP fake service with no routes and no recorded requests."""
	running_local_service.routes.clear()
	running_local_service.requests.clear()
	return running_local_service


@pytest.fixture
def pipe(local_service: FakeService, monkeypatch: pytest.MonkeyPatch) -> PipeStandIn:
	"""Opens every pipe as a socket connected to the plain-HTTP fake service."""
	stand_in = PipeStandIn(lambda: SocketStream(socket.create_connection(("127.0.0.1", local_service.port))))
	monkeypatch.setattr(_pipe, "open_pipe", stand_in.open_pipe)
	return stand_in


@pytest.fixture
def local_client(pipe: PipeStandIn) -> Iterator[EastIndiaClient]:
	"""A client made by ``EastIndiaClient.local()``, whose pipe leads to the plain-HTTP fake service."""
	with EastIndiaClient.local(retry_delay=0.01) as connected:
		yield connected
