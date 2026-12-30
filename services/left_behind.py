"""Whether the Wingman AI that started this Core is gone.

A client that crashes leaves its Core running, with the hotkeys and the
microphone. The next client works with it, and has to know that nobody else
will end it. Only a built Core that a client started is ever left behind: one
that somebody started by hand or from source belongs to them.
"""

import os
import sys
from typing import Callable, Optional

_client_is_gone: Optional[Callable[[], bool]] = None


def _watch_parent() -> Callable[[], bool]:
    if sys.platform != "win32":
        # A process whose parent ended gets another one.
        parent = os.getppid()
        return lambda: os.getppid() != parent

    import ctypes
    from ctypes import wintypes

    # Windows keeps the parent's number and gives it to other processes. A
    # handle stays with the one process.
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    synchronize = 0x00100000
    handle = kernel32.OpenProcess(synchronize, False, os.getppid())
    if not handle:
        return lambda: False
    return lambda: kernel32.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0


def watch_client(sidecar: bool) -> None:
    """Call as early as possible, while the client surely runs."""
    global _client_is_gone
    if sidecar and getattr(sys, "frozen", False):
        try:
            _client_is_gone = _watch_parent()
        except Exception as e:
            # Only a crashed client needs this. Core starts without it.
            print(f"Could not watch the client: {e}", file=sys.stderr)


def is_left_behind() -> bool:
    return _client_is_gone is not None and _client_is_gone()
