"""Is Path of Exile 2 (or Wingman's PoE2 overlay) the window in front?

GGG allows reading the clipboard only while the game or the tool's own overlay
is in front. Per OS, each import guarded:

- macOS: the frontmost normal window from Quartz' window list (NSWorkspace's
  frontmost app goes stale in a process without an AppKit run loop).
- Windows: the foreground window's process and title (ctypes).
- Linux (X11): the active window's class and title via `xprop`, if installed.
  Wayland hides other windows: there it reports False.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Optional

CACHE_SECONDS = 0.5

GAME_NAMES = ("path of exile 2", "pathofexile", "steam_app_2694490")
"""Lowercased parts of a window title, owner, process or class name."""
GAME_BUNDLE_IDS = {"com.ggg.pathofexile2"}
OVERLAY_NAMES = ("wingman ai", "wingman-ai", "wingmanai")
"""The Wingman client, whose PoE2 overlay may be in front."""


@dataclass(frozen=True)
class FrontWindow:
    owner: str = ""
    """App, process or class name."""
    title: str = ""
    bundle_id: str = ""


def is_game(window: Optional[FrontWindow]) -> bool:
    if window is None:
        return False
    if window.bundle_id.lower() in GAME_BUNDLE_IDS:
        return True
    text = f"{window.owner}\n{window.title}".lower()
    return any(name in text for name in GAME_NAMES)


def is_overlay(window: Optional[FrontWindow]) -> bool:
    if window is None:
        return False
    owner = window.owner.lower()
    return any(name in owner for name in OVERLAY_NAMES)


def _front_macos() -> Optional[FrontWindow]:
    import Quartz  # pylint: disable=import-outside-toplevel

    windows = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    for w in windows or []:
        if w.get("kCGWindowLayer") != 0:
            continue
        owner = str(w.get("kCGWindowOwnerName") or "")
        bundle = ""
        try:
            import AppKit  # pylint: disable=import-outside-toplevel

            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
                w.get("kCGWindowOwnerPID")
            )
            if app is not None:
                bundle = str(app.bundleIdentifier() or "")
                exe = app.executableURL()
                if exe is not None:
                    owner = f"{owner}\n{exe.lastPathComponent()}"
        except Exception:
            pass
        return FrontWindow(owner=owner, title=str(w.get("kCGWindowName") or ""), bundle_id=bundle)
    return None


def _front_windows() -> Optional[FrontWindow]:
    import ctypes  # pylint: disable=import-outside-toplevel
    from ctypes import wintypes  # pylint: disable=import-outside-toplevel

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    title_buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, title_buf, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if handle:
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                exe = os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(handle)
    return FrontWindow(owner=exe, title=title_buf.value)


def _xprop(*args: str) -> str:
    return subprocess.run(
        ["xprop", *args], capture_output=True, text=True, timeout=1, check=False
    ).stdout


def _front_linux() -> Optional[FrontWindow]:
    if not os.environ.get("DISPLAY") or not shutil.which("xprop"):
        return None
    active = _xprop("-root", "_NET_ACTIVE_WINDOW")
    window_id = active.strip().split()[-1] if active.strip() else ""
    if not window_id.startswith("0x") or window_id == "0x0":
        return None
    props = _xprop("-id", window_id, "WM_CLASS", "_NET_WM_NAME")
    owner, title = "", ""
    for line in props.splitlines():
        if line.startswith("WM_CLASS"):
            owner = line.split("=", 1)[-1].replace('"', "").strip()
        elif line.startswith("_NET_WM_NAME"):
            title = line.split("=", 1)[-1].strip().strip('"')
    return FrontWindow(owner=owner, title=title)


class GameFocus:
    """The window in front, cached for half a second."""

    def __init__(self):
        system = platform.system()
        self._probe = {"Darwin": _front_macos, "Windows": _front_windows, "Linux": _front_linux}.get(
            system
        )
        self._lock = threading.Lock()
        self._at = 0.0
        self._window: Optional[FrontWindow] = None
        self.overlay_open = False
        """Set by the client while the PoE2 overlay is open."""

    @property
    def supported(self) -> bool:
        return self._probe is not None

    def front(self) -> Optional[FrontWindow]:
        with self._lock:
            now = time.monotonic()
            if now - self._at < CACHE_SECONDS:
                return self._window
            self._at = now
        window = None
        if self._probe:
            try:
                window = self._probe()
            except Exception:
                window = None
        with self._lock:
            self._window = window
        return window

    def game_in_front(self) -> bool:
        return is_game(self.front())

    def may_read_clipboard(self) -> bool:
        """The game or our overlay is in front."""
        window = self.front()
        return is_game(window) or is_overlay(window) or self.overlay_open
