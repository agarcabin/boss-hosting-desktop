"""NDJSON JSON-RPC 2.0 protocol, Bearer token auth, and Windows Named Pipe DACL transport.

Named Pipe path format: ``\\\\.\\pipe\\BossHostingDesktop_<pid>_<nonce>``
Security model:
- Current-user SID DACL (``D:(A;;GA;;;<USER_SID>)``) on Windows Named Pipes.
- 32-byte random hex Bearer token (64 hex chars) passed once over ``stdin`` (never CLI args).
- Constant-time ``hmac.compare_digest`` verification on the mandatory first ``auth.hello`` frame.
- Also provides ``InMemoryConnectionPair`` and ``LoopbackTransport`` for fast isolated unit tests.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hmac
import io
import json
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
from typing import Any, BinaryIO, Protocol

JSONRPC_VERSION = "2.0"
PIPE_PREFIX = r"\\.\pipe\BossHostingDesktop_"
BEARER_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{64}$")
MAX_FRAME_BYTES = 4 * 1024 * 1024  # 4 MiB safety cap per NDJSON line

# Standard JSON-RPC 2.0 error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# Sidecar application error codes
AUTH_REQUIRED = -32001
AUTH_FAILED = -32002
NOT_FOUND = -32004
CONFLICT = -32010
FAILED_PRECONDITION = -32020
ANOMALY_ACTIVE = -32021


class ProtocolError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data = data


# ------------------------------------------------------------------ Token & Pipe Naming

def generate_bearer_token() -> str:
    """Return a 32-byte cryptographically random hex token (64 hex characters)."""
    return secrets.token_hex(32)


def is_valid_bearer_token(token: Any) -> bool:
    return isinstance(token, str) and bool(BEARER_TOKEN_RE.fullmatch(token.strip()))


def verify_bearer_token(expected: str, provided: Any) -> bool:
    if not isinstance(expected, str) or not isinstance(provided, str):
        return False
    a = expected.strip().lower().encode("ascii", errors="ignore")
    b = provided.strip().lower().encode("ascii", errors="ignore")
    if len(a) != 64 or len(b) != 64:
        return False
    return hmac.compare_digest(a, b)


def read_bearer_token_from_stdin(stream: Any = None) -> str:
    """Read a single-line 32-byte hex Bearer token from stdin (never CLI arguments).

    Accepts both formats:
    1. Rust host JSON bootstrap line: ``{"token": "<64-hex>", "pipe": "..."}``
    2. Plain 64-char hex token line (legacy & unit-test compatible)
    """
    src = stream if stream is not None else sys.stdin
    line = src.readline()
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    raw = str(line or "").strip()
    if not raw:
        raise ValueError("invalid_or_missing_stdin_bearer_token")

    token: Any = raw
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError("invalid_or_missing_stdin_bearer_token") from None
        if not isinstance(payload, dict):
            raise ValueError("invalid_or_missing_stdin_bearer_token")
        token = payload.get("token") or payload.get("bearer_token")

    if not is_valid_bearer_token(token):
        raise ValueError("invalid_or_missing_stdin_bearer_token")
    return str(token).strip().lower()


def build_pipe_name(pid: int | None = None, nonce: str | None = None) -> str:
    """Build ``\\\\.\\pipe\\BossHostingDesktop_<pid>_<nonce>``."""
    p = int(os.getpid() if pid is None else pid)
    n = (nonce or secrets.token_hex(8)).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", n):
        raise ValueError("invalid_pipe_nonce")
    return f"{PIPE_PREFIX}{p}_{n}"


def validate_pipe_name(pipe_name: str) -> str:
    if not isinstance(pipe_name, str) or not pipe_name.startswith(PIPE_PREFIX):
        raise ValueError("invalid_pipe_name_prefix")
    suffix = pipe_name[len(PIPE_PREFIX) :]
    if not re.fullmatch(r"\d+_[A-Za-z0-9_-]{4,64}", suffix):
        raise ValueError("invalid_pipe_name_format")
    return pipe_name


# ------------------------------------------------------------------ JSON-RPC 2.0 NDJSON Framing

def encode_message(obj: dict[str, Any]) -> bytes:
    """Encode a JSON-RPC 2.0 dict as a single UTF-8 NDJSON line."""
    raw = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(raw) > MAX_FRAME_BYTES:
        raise ProtocolError(INTERNAL_ERROR, "frame_exceeds_max_bytes")
    return raw


def decode_message(line: bytes | str) -> dict[str, Any]:
    """Decode one NDJSON line and validate JSON-RPC 2.0 envelope."""
    if isinstance(line, bytes):
        if len(line) > MAX_FRAME_BYTES:
            raise ProtocolError(INVALID_REQUEST, "frame_too_large")
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError(PARSE_ERROR, f"invalid_utf8:{exc}") from None
    else:
        text = line
    text = text.strip()
    if not text:
        raise ProtocolError(INVALID_REQUEST, "empty_frame")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError(PARSE_ERROR, f"invalid_json:{exc.msg}") from None
    if not isinstance(obj, dict):
        raise ProtocolError(INVALID_REQUEST, "request_must_be_object")
    if obj.get("jsonrpc") != JSONRPC_VERSION:
        raise ProtocolError(INVALID_REQUEST, "jsonrpc_must_be_2.0")
    return obj


def make_request(method: str, params: dict[str, Any] | None = None, req_id: Any = 1) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def make_response(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}


def make_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": err}


def make_notification(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


# ------------------------------------------------------------------ Transport Abstractions

class RpcConnection(Protocol):
    def read_line(self) -> bytes | None: ...
    def write_line(self, data: bytes) -> None: ...
    def close(self) -> None: ...


class InMemoryConnection:
    """Thread-safe in-memory NDJSON connection endpoint for fast unit tests."""

    def __init__(self, rx: "queue.Queue[bytes | None]", tx: "queue.Queue[bytes | None]") -> None:
        self._rx = rx
        self._tx = tx
        self._closed = threading.Event()

    def read_line(self, timeout: float | None = None) -> bytes | None:
        if self._closed.is_set() and self._rx.empty():
            return None
        try:
            item = self._rx.get(timeout=timeout)
        except queue.Empty:
            return None
        return item

    def write_line(self, data: bytes) -> None:
        if self._closed.is_set():
            raise BrokenPipeError("in_memory_connection_closed")
        self._tx.put(bytes(data))

    def close(self) -> None:
        if not self._closed.is_set():
            self._closed.set()
            self._tx.put(None)
            self._rx.put(None)


def make_in_memory_pair() -> tuple[InMemoryConnection, InMemoryConnection]:
    """Return ``(server_conn, client_conn)`` connected by bidirectional queues."""
    c2s: queue.Queue[bytes | None] = queue.Queue()
    s2c: queue.Queue[bytes | None] = queue.Queue()
    return InMemoryConnection(c2s, s2c), InMemoryConnection(s2c, c2s)


class SocketConnection:
    """Line-buffered TCP loopback NDJSON connection for integration tests."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._rfile = sock.makefile("rb")
        self._lock = threading.Lock()
        self._closed = False

    def read_line(self) -> bytes | None:
        if self._closed:
            return None
        try:
            line = self._rfile.readline(MAX_FRAME_BYTES + 1)
        except OSError:
            return None
        return line if line else None

    def write_line(self, data: bytes) -> None:
        with self._lock:
            if self._closed:
                raise BrokenPipeError("socket_connection_closed")
            self._sock.sendall(data)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._rfile.close()
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass


# ------------------------------------------------------------------ Windows Named Pipe with Current-User DACL

def get_current_user_sid_string() -> str:
    """Return the Windows SID string (``S-1-5-21-...``) of the current process token user."""
    if os.name != "nt":
        raise OSError("windows_sid_requires_windows")
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    TOKEN_QUERY = 0x0008
    TokenUser = 1

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class TOKEN_USER(ctypes.Structure):
        _fields_ = [("User", SID_AND_ATTRIBUTES)]

    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise OSError(ctypes.get_last_error(), "OpenProcessToken failed")
    try:
        needed = wintypes.DWORD(0)
        advapi32.GetTokenInformation(token, TokenUser, None, 0, ctypes.byref(needed))
        buf = ctypes.create_string_buffer(needed.value)
        if not advapi32.GetTokenInformation(token, TokenUser, buf, needed.value, ctypes.byref(needed)):
            raise OSError(ctypes.get_last_error(), "GetTokenInformation failed")
        tu = ctypes.cast(buf, ctypes.POINTER(TOKEN_USER)).contents
        sid_ptr = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(tu.User.Sid, ctypes.byref(sid_ptr)):
            raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW failed")
        try:
            return str(sid_ptr.value)
        finally:
            kernel32.LocalFree(sid_ptr)
    finally:
        kernel32.CloseHandle(token)


def build_current_user_sddl() -> str:
    """Build an SDDL string restricting pipe access solely to the current user SID."""
    sid = get_current_user_sid_string()
    return f"D:(A;;GA;;;{sid})"


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


class WindowsNamedPipeConnection:
    """NDJSON reader/writer wrapping a connected Windows Named Pipe handle.

    Supports both server handles (``is_server=True``) and client handles opened via
    ``CreateFileW`` (``is_server=False``), as well as overlapped I/O so concurrent
    background push events (``write_line``) never deadlock a blocked ``read_line``.
    """

    def __init__(self, handle: int, *, is_server: bool = True, overlapped: bool = False) -> None:
        self._handle = handle
        self._is_server = bool(is_server)
        self._overlapped = bool(overlapped)
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._closed = False
        self._read_ev: int = 0
        self._write_ev: int = 0
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.ReadFile.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        self._kernel32.ReadFile.restype = wintypes.BOOL
        self._kernel32.WriteFile.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        self._kernel32.WriteFile.restype = wintypes.BOOL
        self._kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
        self._kernel32.FlushFileBuffers.restype = wintypes.BOOL
        self._kernel32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
        self._kernel32.DisconnectNamedPipe.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32.CreateEventW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        self._kernel32.CreateEventW.restype = wintypes.HANDLE
        self._kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
        self._kernel32.ResetEvent.restype = wintypes.BOOL
        self._kernel32.GetOverlappedResult.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_OVERLAPPED),
            ctypes.POINTER(wintypes.DWORD),
            wintypes.BOOL,
        ]
        self._kernel32.GetOverlappedResult.restype = wintypes.BOOL
        self._kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        self._kernel32.CancelIoEx.restype = wintypes.BOOL

        if self._overlapped:
            r_ev = self._kernel32.CreateEventW(None, True, False, None)
            w_ev = self._kernel32.CreateEventW(None, True, False, None)
            if not r_ev or not w_ev:
                err = ctypes.get_last_error()
                if r_ev:
                    self._kernel32.CloseHandle(r_ev)
                if w_ev:
                    self._kernel32.CloseHandle(w_ev)
                self._kernel32.CloseHandle(self._handle)
                raise OSError(err, "CreateEventW failed for overlapped named pipe")
            self._read_ev = int(r_ev)
            self._write_ev = int(w_ev)

    def _read_chunk(self) -> bytes:
        ERROR_IO_PENDING = 997
        chunk = ctypes.create_string_buffer(4096)
        read_count = wintypes.DWORD(0)
        if self._overlapped:
            self._kernel32.ResetEvent(self._read_ev)
            ov = _OVERLAPPED(hEvent=self._read_ev)
            ok = self._kernel32.ReadFile(
                self._handle,
                chunk,
                4096,
                ctypes.byref(read_count),
                ctypes.byref(ov),
            )
            if not ok:
                err = ctypes.get_last_error()
                if err == ERROR_IO_PENDING:
                    if not self._kernel32.GetOverlappedResult(
                        self._handle,
                        ctypes.byref(ov),
                        ctypes.byref(read_count),
                        True,
                    ):
                        return b""
                else:
                    return b""
        else:
            ok = self._kernel32.ReadFile(self._handle, chunk, 4096, ctypes.byref(read_count), None)
            if not ok:
                return b""
        if read_count.value == 0:
            return b""
        return chunk.raw[: read_count.value]

    def read_line(self) -> bytes | None:
        with self._read_lock:
            while not self._closed:
                nl = self._buf.find(b"\n")
                if nl != -1:
                    line = bytes(self._buf[: nl + 1])
                    del self._buf[: nl + 1]
                    return line
                if len(self._buf) > MAX_FRAME_BYTES:
                    return bytes(self._buf)
                data = self._read_chunk()
                if not data:
                    if self._buf:
                        rem = bytes(self._buf)
                        self._buf.clear()
                        return rem
                    return None
                self._buf.extend(data)
            return None

    def write_line(self, data: bytes) -> None:
        ERROR_IO_PENDING = 997
        payload = bytes(data)
        with self._lock:
            if self._closed:
                raise BrokenPipeError("named_pipe_closed")
            view = memoryview(payload)
            offset = 0
            total = len(payload)
            while offset < total:
                chunk = bytes(view[offset:])
                written = wintypes.DWORD(0)
                if self._overlapped:
                    self._kernel32.ResetEvent(self._write_ev)
                    ov = _OVERLAPPED(hEvent=self._write_ev)
                    ok = self._kernel32.WriteFile(
                        self._handle,
                        chunk,
                        len(chunk),
                        ctypes.byref(written),
                        ctypes.byref(ov),
                    )
                    if not ok:
                        err = ctypes.get_last_error()
                        if err == ERROR_IO_PENDING:
                            if not self._kernel32.GetOverlappedResult(
                                self._handle,
                                ctypes.byref(ov),
                                ctypes.byref(written),
                                True,
                            ):
                                raise OSError(ctypes.get_last_error(), "WriteFile overlapped on named pipe failed")
                        else:
                            raise OSError(err, "WriteFile on named pipe failed")
                else:
                    ok = self._kernel32.WriteFile(
                        self._handle,
                        chunk,
                        len(chunk),
                        ctypes.byref(written),
                        None,
                    )
                    if not ok:
                        raise OSError(ctypes.get_last_error(), "WriteFile on named pipe failed")
                if written.value == 0:
                    raise BrokenPipeError("named_pipe_wrote_zero_bytes")
                offset += int(written.value)
            if not self._overlapped:
                self._kernel32.FlushFileBuffers(self._handle)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._overlapped:
                try:
                    self._kernel32.CancelIoEx(self._handle, None)
                except Exception:
                    pass
        with self._read_lock:
            if self._is_server:
                try:
                    if not self._overlapped:
                        self._kernel32.FlushFileBuffers(self._handle)
                    self._kernel32.DisconnectNamedPipe(self._handle)
                except Exception:
                    pass
            try:
                self._kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            if self._read_ev:
                try:
                    self._kernel32.CloseHandle(self._read_ev)
                except Exception:
                    pass
                self._read_ev = 0
            if self._write_ev:
                try:
                    self._kernel32.CloseHandle(self._write_ev)
                except Exception:
                    pass
                self._write_ev = 0


def create_secured_named_pipe(pipe_name: str) -> int:
    """Create a Windows Named Pipe with a current-user-only DACL (rejects remote clients)."""
    if os.name != "nt":
        raise OSError("named_pipe_requires_windows")
    validated = validate_pipe_name(pipe_name)
    sddl = build_current_user_sddl()

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    kernel32.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
    ]
    kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]

    sd = ctypes.c_void_p()
    SDDL_REVISION_1 = 1
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, SDDL_REVISION_1, ctypes.byref(sd), None
    ):
        raise OSError(ctypes.get_last_error(), "ConvertStringSecurityDescriptorToSecurityDescriptorW failed")

    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), sd, False)
    PIPE_ACCESS_DUPLEX = 0x00000003
    PIPE_TYPE_BYTE = 0x00000000
    PIPE_READMODE_BYTE = 0x00000000
    PIPE_WAIT = 0x00000000
    PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    try:
        handle = kernel32.CreateNamedPipeW(
            validated,
            PIPE_ACCESS_DUPLEX,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            4,
            65536,
            65536,
            0,
            ctypes.byref(sa),
        )
        if handle == INVALID_HANDLE_VALUE or not handle:
            raise OSError(ctypes.get_last_error(), "CreateNamedPipeW failed")
        return int(handle)
    finally:
        kernel32.LocalFree(sd)


def accept_named_pipe(handle: int) -> WindowsNamedPipeConnection:
    """Block until a local authorized client connects to ``handle``."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.ConnectNamedPipe.restype = wintypes.BOOL
    ERROR_PIPE_CONNECTED = 535
    ok = kernel32.ConnectNamedPipe(handle, None)
    if not ok and ctypes.get_last_error() != ERROR_PIPE_CONNECTED:
        raise OSError(ctypes.get_last_error(), "ConnectNamedPipe failed")
    return WindowsNamedPipeConnection(handle, is_server=True, overlapped=False)


def connect_named_pipe_client(pipe_name: str, timeout_sec: float = 10.0) -> WindowsNamedPipeConnection:
    """Connect as a Win32 Named Pipe client to an existing host-created pipe.

    Handles transient ``ERROR_PIPE_BUSY`` via ``WaitNamedPipeW`` and ``ERROR_FILE_NOT_FOUND``
    via bounded backoff until ``timeout_sec`` elapses. Uses ``FILE_FLAG_OVERLAPPED`` so
    background event pushes can write concurrently while the RPC loop waits in ``ReadFile``.
    """
    if os.name != "nt":
        raise OSError("named_pipe_requires_windows")
    validated = validate_pipe_name(pipe_name)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    kernel32.WaitNamedPipeW.restype = wintypes.BOOL

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    FILE_FLAG_OVERLAPPED = 0x40000000
    ERROR_FILE_NOT_FOUND = 2
    ERROR_PIPE_BUSY = 231
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    backoff = 0.02
    last_error = 0

    while True:
        handle = kernel32.CreateFileW(
            validated,
            GENERIC_READ | GENERIC_WRITE,
            0,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            None,
        )
        if handle != INVALID_HANDLE_VALUE and handle:
            return WindowsNamedPipeConnection(int(handle), is_server=False, overlapped=True)

        err = ctypes.get_last_error()
        last_error = err
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break

        if err == ERROR_PIPE_BUSY:
            wait_ms = max(1, min(int(remaining * 1000), 500))
            kernel32.WaitNamedPipeW(validated, wait_ms)
            continue

        if err == ERROR_FILE_NOT_FOUND:
            time.sleep(min(backoff, remaining))
            backoff = min(backoff * 1.5, 0.1)
            continue

        raise OSError(err, f"CreateFileW failed for named pipe {validated}")

    raise TimeoutError(f"timed_out_connecting_named_pipe:{validated}:last_error={last_error}")
