"""Zero-dependency Windows Named Pipe IPC (\\\\.\\pipe\\PenumbradIPC)."""

import ctypes
from ctypes import wintypes
import threading
from typing import Callable

from .win32_types import (
    ERROR_BROKEN_PIPE,
    ERROR_MORE_DATA,
    ERROR_PIPE_BUSY,
    ERROR_PIPE_CONNECTED,
    INVALID_HANDLE_VALUE,
    kernel32,
)

PIPE_NAME = r"\\.\pipe\PenumbradIPC"
PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_UNLIMITED_INSTANCES = 255
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3


def send_command(command: str, timeout_ms: int = 4000) -> str | None:
    """Connect to running penumbrad daemon over Named Pipe, send command, return reply."""
    for _ in range(3):
        h_pipe = kernel32.CreateFileW(
            PIPE_NAME,
            GENERIC_READ | GENERIC_WRITE,
            0,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if h_pipe and h_pipe != INVALID_HANDLE_VALUE:
            break
        err = kernel32.GetLastError()
        if err == ERROR_PIPE_BUSY:
            kernel32.WaitNamedPipeW(PIPE_NAME, min(2000, timeout_ms))
            continue
        return None
    else:
        return None

    try:
        payload = (command.strip() + "\n").encode("utf-8")
        written = wintypes.DWORD(0)
        if not kernel32.WriteFile(h_pipe, payload, len(payload), ctypes.byref(written), None):
            return None
        kernel32.FlushFileBuffers(h_pipe)

        chunks = []
        buf = (ctypes.c_char * 4096)()
        while True:
            read = wintypes.DWORD(0)
            ok = kernel32.ReadFile(h_pipe, buf, 4096, ctypes.byref(read), None)
            if read.value > 0:
                chunks.append(bytes(buf[: read.value]))
            if not ok:
                err = kernel32.GetLastError()
                if err == ERROR_MORE_DATA:
                    continue
                break
            if read.value == 0:
                break
        return b"".join(chunks).decode("utf-8", errors="replace")
    finally:
        kernel32.CloseHandle(h_pipe)


class PipeServer:
    """Lightweight blocking Named Pipe listener thread (0% CPU until client connects)."""

    def __init__(self, handler: Callable[[str], str]) -> None:
        self._handler = handler
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="PenumbradPipe", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # Wake blocking ConnectNamedPipe cleanly if idle
        try:
            send_command("PING", timeout_ms=200)
        except Exception:
            pass

    def _serve(self) -> None:
        while not self._stop.is_set():
            h_pipe = kernel32.CreateNamedPipeW(
                PIPE_NAME,
                PIPE_ACCESS_DUPLEX,
                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
                PIPE_UNLIMITED_INSTANCES,
                8192,
                1024,
                0,
                None,
            )
            if not h_pipe or h_pipe == INVALID_HANDLE_VALUE:
                break
            try:
                connected = kernel32.ConnectNamedPipe(h_pipe, None)
                if not connected and kernel32.GetLastError() != ERROR_PIPE_CONNECTED:
                    continue
                if self._stop.is_set():
                    break

                buf = (ctypes.c_char * 1024)()
                read = wintypes.DWORD(0)
                if kernel32.ReadFile(h_pipe, buf, 1024, ctypes.byref(read), None) and read.value > 0:
                    cmd = bytes(buf[: read.value]).decode("utf-8", errors="replace").strip()
                    if cmd == "PING":
                        reply = "PONG\n"
                    else:
                        try:
                            reply = self._handler(cmd)
                        except Exception as exc:
                            reply = f"ERROR: {exc}\n"
                    out = reply.encode("utf-8")
                    written = wintypes.DWORD(0)
                    kernel32.WriteFile(h_pipe, out, len(out), ctypes.byref(written), None)
                    kernel32.FlushFileBuffers(h_pipe)
            except Exception:
                pass
            finally:
                kernel32.DisconnectNamedPipe(h_pipe)
                kernel32.CloseHandle(h_pipe)
