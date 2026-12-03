"""The local connection: a client made by ``EastIndiaClient.local()``, or by ``from_env`` with a named pipe's address, sends the
same requests as over mutual TLS, as plain HTTP through the pipe.

Windows named pipes do not exist here, so ``endia._pipe.open_pipe`` is replaced by a stand-in that gives a connected socket: to
the plain-HTTP fake service, or to a socket pair whose other end the test drives itself. Everything above the pipe runs as it
would on Windows: httpx, httpcore, the WebSocket protocol, the time limits and the error messages.
"""

import base64
import io
import json
import socket
import sys
import tarfile
import threading
from pathlib import Path

import pytest
from aiohttp import web
from conftest import PipeStandIn, SocketStream
from fake_service import FakeService, Handler
from test_execs import EXEC_ID, _serve_exec

from endia import (
	LOCAL_MACHINE,
	ConnectionFailure,
	EastIndiaApiError,
	EastIndiaClient,
	EastIndiaConnectionError,
	ErrorCode,
	ExecTimeoutError,
	_pipe,
)
from endia.execs import StreamKind, encode_frame

GUEST_PIPE = "\\\\.\\pipe\\eastindia_guest"
VERSION = {
	"version": "0.17.0",
	"apiVersion": "1",
	"gitCommit": "35c4f8f",
	"built": "2026-12-01T09:00:00.0000000Z",
	"os": "windows",
	"arch": "amd64",
	"guestServiceVersion": "0.17.0",
}

# Examples of use


def test_local_client_reads_through_the_guest_services_pipe_with_no_certificate(
	local_service: FakeService, pipe: PipeStandIn, local_client: EastIndiaClient
) -> None:
	local_service.route("GET", "/v1/version", _answer(VERSION))

	read = local_client.version()

	assert read.version == "0.17.0"
	assert pipe.opened == [GUEST_PIPE]
	assert local_client.address == GUEST_PIPE
	(sent,) = local_service.requests_to("GET", "/v1/version")
	assert sent.headers["Host"] == "localhost"


def test_requests_one_after_another_share_one_opening_of_the_pipe(
	local_service: FakeService, pipe: PipeStandIn, local_client: EastIndiaClient
) -> None:
	local_service.route("GET", "/v1/version", _answer(VERSION))

	local_client.version()
	local_client.version()

	assert pipe.opened == [GUEST_PIPE]


def test_local_client_names_another_pipe_when_asked(local_service: FakeService, pipe: PipeStandIn) -> None:
	local_service.route("GET", "/v1/version", _answer(VERSION))

	with EastIndiaClient.local("eastindia_engine") as engine:
		engine.version()

	assert pipe.opened == ["\\\\.\\pipe\\eastindia_engine"]


def test_from_env_with_a_pipe_address_connects_through_the_pipe_without_certificate_files(
	local_service: FakeService, pipe: PipeStandIn, tmp_path: Path
) -> None:
	local_service.route("GET", "/v1/version", _answer(VERSION))
	environment = {"EASTINDIA_CONFIG": str(tmp_path), "EASTINDIA_HOST": "npipe:////./pipe/eastindia_guest"}

	with EastIndiaClient.from_env(environment) as client:
		client.version()

	assert pipe.opened == [GUEST_PIPE]


def test_changing_request_after_a_dropped_pipe_is_sent_again_with_the_same_key(
	local_service: FakeService, pipe: PipeStandIn, local_client: EastIndiaClient
) -> None:
	async def start(request: web.Request) -> web.Response:
		# The first attempt loses its pipe before any reply.
		if len(local_service.requests_to("POST", request.path)) == 1:
			assert request.transport is not None
			request.transport.abort()
		return web.json_response(
			{
				"id": "1" * 32,
				"kind": "start",
				"target": LOCAL_MACHINE,
				"state": "running",
				"created": "2026-12-03T09:00:00Z",
				"caller": "test",
			}
		)

	local_service.route("POST", f"/v1/machines/{LOCAL_MACHINE}/start", start)

	local_client.machines.start(LOCAL_MACHINE)

	attempts = local_service.requests_to("POST", f"/v1/machines/{LOCAL_MACHINE}/start")
	assert len(attempts) == 2
	assert len({attempt.headers["Idempotency-Key"] for attempt in attempts}) == 1
	assert pipe.opened == [GUEST_PIPE, GUEST_PIPE]


def test_copy_in_streams_a_file_of_several_upload_pieces_through_the_pipe(
	local_service: FakeService, local_client: EastIndiaClient, tmp_path: Path
) -> None:
	# Over 1 MiB, so that the upload is written to the pipe in more than one piece.
	content = bytes(range(256)) * 10000
	(tmp_path / "data.bin").write_bytes(content)

	async def stat(_: web.Request) -> web.Response:
		missing = {"code": "NOT_FOUND", "message": "Nothing is at the path.", "fieldPath": "path"}
		return web.Response(status=404, headers={"X-EastIndia-Error": base64.b64encode(json.dumps(missing).encode()).decode()})

	local_service.route("HEAD", f"/v1/machines/{LOCAL_MACHINE}/archive", stat)
	local_service.route("PUT", f"/v1/machines/{LOCAL_MACHINE}/archive", _answer({}))

	local_client.archives.copy_in(LOCAL_MACHINE, tmp_path / "data.bin", "C:/Tests/data.bin")

	(written,) = local_service.requests_to("PUT", f"/v1/machines/{LOCAL_MACHINE}/archive")
	with tarfile.open(fileobj=io.BytesIO(written.body)) as tar:
		member = tar.extractfile("data.bin")
		assert member is not None
		assert member.read() == content


def test_copy_out_reads_an_archive_streamed_in_pieces_through_the_pipe(
	local_service: FakeService, local_client: EastIndiaClient, tmp_path: Path
) -> None:
	content = bytes(range(256)) * 10000
	stat = {"name": "data.bin", "size": len(content), "mode": "file", "mtime": "2026-12-03T09:00:00.0000000Z", "linkTarget": None}
	header = {"X-EastIndia-Path-Stat": base64.b64encode(json.dumps(stat).encode()).decode()}
	archive = io.BytesIO()
	with tarfile.open(fileobj=archive, mode="w") as tar:
		entry = tarfile.TarInfo("data.bin")
		entry.size = len(content)
		tar.addfile(entry, io.BytesIO(content))

	async def head(_: web.Request) -> web.Response:
		return web.Response(headers=header)

	async def get(request: web.Request) -> web.StreamResponse:
		response = web.StreamResponse(headers={**header, "Content-Type": "application/x-tar"})
		response.enable_chunked_encoding()
		await response.prepare(request)
		whole = archive.getvalue()
		for start in range(0, len(whole), 65536):
			await response.write(whole[start : start + 65536])
		await response.write_eof()
		return response

	local_service.route("HEAD", f"/v1/machines/{LOCAL_MACHINE}/archive", head)
	local_service.route("GET", f"/v1/machines/{LOCAL_MACHINE}/archive", get)

	local_client.archives.copy_out(LOCAL_MACHINE, "C:/Tests/data.bin", tmp_path / "copied.bin")

	assert (tmp_path / "copied.bin").read_bytes() == content


def test_attached_exec_sends_its_input_and_reads_its_output_over_a_websocket_on_the_pipe(
	local_service: FakeService, pipe: PipeStandIn, local_client: EastIndiaClient
) -> None:
	_serve_exec(local_service, frames=[(2, b"reading\r\n")], exit_code=0, echo_input=True, machine=LOCAL_MACHINE)

	result = local_client.execs.run(LOCAL_MACHINE, ["findstr", "x"], stdin=b"one\r\ntwo\r\n")

	assert (result.exit_code, result.stdout, result.stderr) == (0, b"one\r\ntwo\r\n", b"reading\r\n")
	(upgrade,) = local_service.requests_to("GET", f"/v1/execs/{EXEC_ID}/start")
	assert upgrade.headers["Upgrade"].lower() == "websocket"


def test_attached_exec_past_its_timeout_is_stopped_and_its_websocket_on_the_pipe_closed(
	local_service: FakeService, local_client: EastIndiaClient
) -> None:
	async def create(_: web.Request) -> web.Response:
		return web.json_response({"id": EXEC_ID})

	async def start(request: web.Request) -> web.WebSocketResponse:
		socket = web.WebSocketResponse()
		await socket.prepare(request)
		await socket.send_bytes(encode_frame(StreamKind.STDOUT, b"waiting for a dialog\r\n"))
		async for _ in socket:  # the program hangs until the client closes the WebSocket
			pass
		return socket

	async def inspect(_: web.Request) -> web.Response:
		return web.json_response(
			{
				"id": EXEC_ID,
				"machine": LOCAL_MACHINE,
				"cmd": ["setup.exe"],
				"tty": False,
				"detached": False,
				"running": True,
				"processId": 4242,
			}
		)

	local_service.route("POST", f"/v1/machines/{LOCAL_MACHINE}/exec", create)
	local_service.route("GET", f"/v1/execs/{EXEC_ID}/start", start)
	local_service.route("GET", f"/v1/execs/{EXEC_ID}", inspect)
	local_service.route("POST", f"/v1/machines/{LOCAL_MACHINE}/processes/4242/stop", _answer({"exitCode": 1}))

	with pytest.raises(ExecTimeoutError) as raised:
		local_client.execs.run(LOCAL_MACHINE, ["setup.exe"], timeout=0.2)

	assert raised.value.stdout == b"waiting for a dialog\r\n"
	assert len(local_service.requests_to("POST", f"/v1/machines/{LOCAL_MACHINE}/processes/4242/stop")) == 1


def test_idle_connection_the_service_closed_is_replaced_by_a_new_opening_of_the_pipe(monkeypatch: pytest.MonkeyPatch) -> None:
	services: list[threading.Thread] = []

	def connect() -> _pipe.PipeStream:
		client_end, service_end = socket.socketpair()
		service = threading.Thread(target=_answer_once_then_close, args=(service_end,))
		service.start()
		services.append(service)
		return SocketStream(client_end)

	stand_in = PipeStandIn(connect)
	monkeypatch.setattr(_pipe, "open_pipe", stand_in.open_pipe)

	with EastIndiaClient.local() as client:
		client.version()
		services[0].join()  # the service has answered and closed its end of the first pipe
		client.version()

	assert stand_in.opened == [GUEST_PIPE, GUEST_PIPE]


# Examples of misuse


def test_read_that_gets_no_answer_in_time_fails_timed_out(monkeypatch: pytest.MonkeyPatch) -> None:
	client_end, service_end = socket.socketpair()
	monkeypatch.setattr(_pipe, "open_pipe", PipeStandIn(lambda: SocketStream(client_end)).open_pipe)

	try:
		with EastIndiaClient.local(request_timeout=0.2) as client, pytest.raises(EastIndiaConnectionError) as failed:
			client.version()
		received = service_end.recv(65536)
	finally:
		service_end.close()

	assert failed.value.failure is ConnectionFailure.TIMED_OUT
	assert str(failed.value) == f"The EastIndia service at {GUEST_PIPE} did not answer in time."
	assert received.startswith(b"GET /v1/version HTTP/1.1\r\n")


def test_refused_upgrade_on_the_pipe_reads_the_refusal_from_its_body(local_service: FakeService, local_client: EastIndiaClient) -> None:
	refusal = {"code": "MACHINE_NOT_RUNNING", "message": "The machine local is not running.", "fieldPath": None}
	local_service.route("GET", f"/v1/execs/{EXEC_ID}/start", _answer(refusal, status=409))

	with pytest.raises(EastIndiaApiError) as refused:
		local_client.execs.attach(EXEC_ID)

	assert refused.value.code == ErrorCode.MACHINE_NOT_RUNNING


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has named pipes")
def test_local_client_on_a_computer_without_named_pipes_says_so() -> None:
	with EastIndiaClient.local(request_retries=0) as client, pytest.raises(EastIndiaConnectionError) as failed:
		client.version()

	assert failed.value.failure is ConnectionFailure.UNREACHABLE
	assert str(failed.value) == (
		f"Cannot connect to {GUEST_PIPE}: named pipes exist only on Windows, and this computer runs {sys.platform}. "
		"Run the test on Windows inside an EastIndia machine, or connect to the service over TCP."
	)


def test_pipe_that_does_not_exist_says_the_guest_service_is_not_installed_or_not_running(monkeypatch: pytest.MonkeyPatch) -> None:
	_refuse_pipe(monkeypatch, 2)

	with EastIndiaClient.local() as client, pytest.raises(EastIndiaConnectionError) as failed:
		client.version()

	assert failed.value.failure is ConnectionFailure.UNREACHABLE
	assert failed.value.address == GUEST_PIPE
	assert str(failed.value) == (
		f"Cannot connect to {GUEST_PIPE}: the pipe does not exist, so the EastIndia service that answers on it is not installed or "
		"not running. Inside an EastIndia machine that service is the EastIndia guest service; install or start it."
	)


def test_pipe_windows_refused_says_the_caller_must_be_an_administrator(monkeypatch: pytest.MonkeyPatch) -> None:
	_refuse_pipe(monkeypatch, 5)

	with EastIndiaClient.local() as client, pytest.raises(EastIndiaConnectionError) as failed:
		client.execs.attach(EXEC_ID)

	assert str(failed.value) == (
		f"Cannot connect to {GUEST_PIPE}: Windows refused this account access to the pipe. The guest service's pipe admits "
		"administrators only; run the test as an administrator, from an elevated process."
	)


def test_pipe_refused_for_another_reason_names_the_windows_error() -> None:
	assert _pipe.describe_refusal(GUEST_PIPE, 87) == f"Cannot connect to {GUEST_PIPE}: Windows refused to open the pipe, with error 87."


def test_constructor_given_a_pipe_address_points_to_local(tmp_path: Path) -> None:
	with pytest.raises(ValueError, match=r"EastIndiaClient\.local\('eastindia_guest'\)"):
		EastIndiaClient("npipe:////./pipe/eastindia_guest", ca_file=tmp_path, cert_file=tmp_path, key_file=tmp_path)


@pytest.mark.parametrize("name", ["", "a/b", "a\\b"])
def test_local_client_refuses_a_pipe_name_that_is_not_one_name(name: str) -> None:
	with pytest.raises(ValueError, match="name of a named pipe"):
		EastIndiaClient.local(name)


def _answer(body: object, status: int = 200) -> Handler:
	async def handler(_: web.Request) -> web.Response:
		return web.json_response(body, status=status)

	return handler


def _refuse_pipe(monkeypatch: pytest.MonkeyPatch, error: int) -> None:
	def refuse(path: str, timeout: float | None) -> _pipe.PipeStream:
		raise _pipe.PipeUnavailableError(_pipe.describe_refusal(path, error))

	monkeypatch.setattr(_pipe, "open_pipe", refuse)


def _answer_once_then_close(service_end: socket.socket) -> None:
	"""Plays the service on one pipe: reads one request, answers it keeping the connection open, then closes its end."""
	with service_end:
		received = b""
		while b"\r\n\r\n" not in received:
			received += service_end.recv(65536)
		body = json.dumps(VERSION).encode()
		service_end.sendall(
			b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
		)
