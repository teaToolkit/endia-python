"""A Windows named pipe opened as a duplex byte stream: the one part of the local connection that calls Windows.

``open_pipe`` is the seam between the pipe and everything above it. HTTP and the exec WebSocket read and write a ``PipeStream``
and never call Windows themselves, so a test can hand them a connected socket in place of the pipe.

The pipe is opened for overlapped I/O, in which a read and a write proceed at the same time and a read can be abandoned when its
time runs out. A pipe opened without it lets one transfer at a time through, so a client writing a program's input while the
program waits for its output to be read would wait for ever.
"""

import sys
import threading
import time
from typing import Protocol

PIPE_PREFIX = "\\\\.\\pipe\\"
"""What every named pipe's path on this computer begins with: ``\\\\.\\pipe\\``."""

_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5


class PipeStream(Protocol):
	"""A connected duplex byte stream, as the pipe gives it."""

	def read(self, max_bytes: int, timeout: float | None) -> bytes:
		"""Gives the bytes that have arrived, at most ``max_bytes``, as soon as there are any; empty once the other end has closed.

		Raises:
			TimeoutError: No byte arrived within ``timeout`` seconds; None waits without limit.
		"""
		...

	def write(self, data: bytes) -> None:
		"""Writes every byte of ``data``.

		Raises:
			OSError: The other end has closed, or this stream has.
		"""
		...

	def readable(self) -> bool:
		"""Whether a read would return at once, because bytes are waiting or the other end has closed."""
		...

	def close(self) -> None:
		"""Closes the stream; a read or a write waiting in another thread then ends."""
		...


class PipeUnavailableError(Exception):
	"""The pipe could not be opened for a reason that a person must act on. The message says what happened and what to do."""


def pipe_path(name: str) -> str:
	"""Gives the path of the pipe with this name on this computer, such as ``\\\\.\\pipe\\eastindia_guest``."""
	return PIPE_PREFIX + name


def describe_refusal(path: str, error: int) -> str:
	"""Says, for a person, why Windows refused to open the pipe at ``path`` with this Windows error code, and what to do."""
	if error == _ERROR_FILE_NOT_FOUND:
		return (
			f"Cannot connect to {path}: the pipe does not exist, so the EastIndia service that answers on it is not installed or "
			"not running. Inside an EastIndia machine that service is the EastIndia guest service; install or start it."
		)
	if error == _ERROR_ACCESS_DENIED:
		return (
			f"Cannot connect to {path}: Windows refused this account access to the pipe. The guest service's pipe admits "
			"administrators only; run the test as an administrator, from an elevated process."
		)
	return f"Cannot connect to {path}: Windows refused to open the pipe, with error {error}."


def open_pipe(path: str, timeout: float | None) -> PipeStream:
	"""Opens the named pipe at ``path`` for reading and writing.

	While every instance of the pipe is busy with another client, it waits for one to come free, for at most ``timeout`` seconds.

	Raises:
		PipeUnavailableError: This is not Windows, the pipe does not exist, or Windows refused this account.
		TimeoutError: Every instance of the pipe stayed busy for ``timeout`` seconds.
	"""
	if sys.platform == "win32":
		return _WindowsPipe.open(path, timeout)
	raise PipeUnavailableError(
		f"Cannot connect to {path}: named pipes exist only on Windows, and this computer runs {sys.platform}. "
		"Run the test on Windows inside an EastIndia machine, or connect to the service over TCP."
	)


if sys.platform == "win32":
	import ctypes
	from ctypes import wintypes

	_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

	_GENERIC_READ_WRITE = 0x80000000 | 0x40000000
	_OPEN_EXISTING = 3
	_FILE_FLAG_OVERLAPPED = 0x40000000
	# The service may learn who the caller is but may not act as the caller. A program that creates a pipe of the same name first
	# therefore cannot use the caller's rights.
	_SECURITY_SQOS_IDENTIFICATION = 0x00100000 | 0x00010000
	_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
	_INFINITE = 0xFFFFFFFF
	_WAIT_TIMEOUT = 0x102
	_ERROR_BROKEN_PIPE = 109
	_ERROR_PIPE_BUSY = 231
	_ERROR_PIPE_NOT_CONNECTED = 233
	_ERROR_IO_PENDING = 997
	_ERROR_OPERATION_ABORTED = 995
	_ENDED = frozenset({_ERROR_BROKEN_PIPE, _ERROR_PIPE_NOT_CONNECTED, _ERROR_OPERATION_ABORTED})

	class _Overlapped(ctypes.Structure):
		_fields_ = [
			("internal", ctypes.c_void_p),
			("internal_high", ctypes.c_void_p),
			("offset", wintypes.DWORD),
			("offset_high", wintypes.DWORD),
			("event", wintypes.HANDLE),
		]

	_LPDWORD = ctypes.POINTER(wintypes.DWORD)
	_kernel32.CreateFileW.argtypes = [
		wintypes.LPCWSTR,
		wintypes.DWORD,
		wintypes.DWORD,
		wintypes.LPVOID,
		wintypes.DWORD,
		wintypes.DWORD,
		wintypes.HANDLE,
	]
	_kernel32.CreateFileW.restype = wintypes.HANDLE
	_kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
	_kernel32.WaitNamedPipeW.restype = wintypes.BOOL
	_kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
	_kernel32.CreateEventW.restype = wintypes.HANDLE
	for _transfer_function in (_kernel32.ReadFile, _kernel32.WriteFile):
		_transfer_function.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, _LPDWORD, ctypes.POINTER(_Overlapped)]
		_transfer_function.restype = wintypes.BOOL
	_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
	_kernel32.WaitForSingleObject.restype = wintypes.DWORD
	_kernel32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Overlapped), _LPDWORD, wintypes.BOOL]
	_kernel32.GetOverlappedResult.restype = wintypes.BOOL
	_kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Overlapped)]
	_kernel32.CancelIoEx.restype = wintypes.BOOL
	_kernel32.PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, _LPDWORD, _LPDWORD, _LPDWORD]
	_kernel32.PeekNamedPipe.restype = wintypes.BOOL
	_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
	_kernel32.CloseHandle.restype = wintypes.BOOL

	def _milliseconds(seconds: float | None) -> int:
		return _INFINITE if seconds is None else min(max(0, int(seconds * 1000)), _INFINITE - 1)

	class _WindowsPipe:
		"""A pipe handle opened for overlapped I/O.

		The handle is closed only when no transfer is using it: ``close`` cancels the transfers in progress, and the last of them
		to finish closes the handle, so that no transfer ever reaches a handle that Windows has given to something else.
		"""

		def __init__(self, handle: int) -> None:
			self._handle = handle
			self._lock = threading.Lock()
			self._closed = False
			self._transfers = 0

		@classmethod
		def open(cls, path: str, timeout: float | None) -> "_WindowsPipe":
			deadline = None if timeout is None else time.monotonic() + timeout
			while True:
				handle = _kernel32.CreateFileW(
					path, _GENERIC_READ_WRITE, 0, None, _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED | _SECURITY_SQOS_IDENTIFICATION, None
				)
				if handle != _INVALID_HANDLE_VALUE:
					return cls(handle)
				error = ctypes.get_last_error()
				if error != _ERROR_PIPE_BUSY:
					raise PipeUnavailableError(describe_refusal(path, error))
				remaining = None if deadline is None else deadline - time.monotonic()
				if remaining is not None and remaining <= 0:
					raise TimeoutError(f"Every instance of the pipe {path} stayed busy.")
				# WaitNamedPipeW returns when an instance comes free or the time runs out. The next CreateFileW call shows which happened.
				_kernel32.WaitNamedPipeW(path, _milliseconds(remaining))

		def read(self, max_bytes: int, timeout: float | None) -> bytes:
			buffer = ctypes.create_string_buffer(max_bytes)
			try:
				count = self._transfer(_kernel32.ReadFile, buffer, max_bytes, timeout)
			except OSError as failed:
				if failed.winerror in _ENDED:
					return b""
				raise
			return buffer.raw[:count]

		def write(self, data: bytes) -> None:
			view = memoryview(data)
			while view:
				buffer = ctypes.create_string_buffer(bytes(view), len(view))
				view = view[self._transfer(_kernel32.WriteFile, buffer, len(view), None) :]

		def readable(self) -> bool:
			with self._lock:
				if self._closed:
					return True
				waiting = wintypes.DWORD()
				return not _kernel32.PeekNamedPipe(self._handle, None, 0, None, ctypes.byref(waiting), None) or waiting.value > 0

		def close(self) -> None:
			with self._lock:
				if self._closed:
					return
				self._closed = True
				if self._transfers:
					_kernel32.CancelIoEx(self._handle, None)
				else:
					_kernel32.CloseHandle(self._handle)

		def _transfer(
			self, operation: "ctypes._NamedFuncPointer", buffer: "ctypes.Array[ctypes.c_char]", length: int, timeout: float | None
		) -> int:
			"""Starts one read or write and waits for it, for at most ``timeout`` seconds; gives the count of bytes moved."""
			with self._lock:
				if self._closed:
					raise ctypes.WinError(_ERROR_OPERATION_ABORTED)
				self._transfers += 1
			overlapped = _Overlapped()
			overlapped.event = _kernel32.CreateEventW(None, True, False, None)
			try:
				if not overlapped.event:
					raise ctypes.WinError(ctypes.get_last_error())
				moved = wintypes.DWORD()
				timed_out = False
				if not operation(self._handle, buffer, length, None, ctypes.byref(overlapped)):
					error = ctypes.get_last_error()
					if error != _ERROR_IO_PENDING:
						raise ctypes.WinError(error)
					# When close() ran before this transfer started, its CancelIoEx call missed the transfer, so this call cancels it here.
					if self._closed:
						_kernel32.CancelIoEx(self._handle, ctypes.byref(overlapped))
					if _kernel32.WaitForSingleObject(overlapped.event, _milliseconds(timeout)) == _WAIT_TIMEOUT:
						_kernel32.CancelIoEx(self._handle, ctypes.byref(overlapped))
						timed_out = True
				# Waits until Windows has finished with the buffer, which a cancelled transfer also needs.
				if _kernel32.GetOverlappedResult(self._handle, ctypes.byref(overlapped), ctypes.byref(moved), True):
					return moved.value
				error = ctypes.get_last_error()
				if timed_out and error == _ERROR_OPERATION_ABORTED:
					raise TimeoutError("No byte arrived on the pipe in time.")
				raise ctypes.WinError(error)
			finally:
				if overlapped.event:
					_kernel32.CloseHandle(overlapped.event)
				with self._lock:
					self._transfers -= 1
					if self._closed and not self._transfers:
						_kernel32.CloseHandle(self._handle)
