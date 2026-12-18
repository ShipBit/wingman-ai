"""Items copied in game (Ctrl/Cmd+C over an item).

GGG's rule: read the clipboard once per change and only while the game or our
overlay is in front. So the watcher only polls the clipboard's change counter,
which reveals nothing, and reads the text once when the counter moved while
`may_read()` says yes. Other apps' copies are never read.

macOS: NSPasteboard's changeCount (pyobjc). Windows: GetClipboardSequenceNumber
(ctypes). Linux has no change counter without reading the clipboard, so there
the watcher does nothing for now (`supported` is False).

`ClipboardWatcher.write` puts text of ours on the clipboard (the vendor search
string) and marks that change as seen, so the watcher never reads it back.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import threading
import time
from typing import Callable, Optional

POLL_SECONDS = 0.25


class _MacClipboard:
    def __init__(self):
        import AppKit  # pylint: disable=import-outside-toplevel

        self._appkit = AppKit

    def counter(self) -> int:
        return int(self._appkit.NSPasteboard.generalPasteboard().changeCount())

    def read(self) -> Optional[str]:
        pb = self._appkit.NSPasteboard.generalPasteboard()
        text = pb.stringForType_(self._appkit.NSPasteboardTypeString)
        return str(text) if text is not None else None

    def write(self, text: str) -> None:
        pb = self._appkit.NSPasteboard.generalPasteboard()
        pb.clearContents()
        pb.setString_forType_(text, self._appkit.NSPasteboardTypeString)


class _WindowsClipboard:
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    def __init__(self):
        import ctypes  # pylint: disable=import-outside-toplevel
        from ctypes import wintypes  # pylint: disable=import-outside-toplevel

        self._ctypes = ctypes
        self._user32 = ctypes.windll.user32
        self._kernel32 = ctypes.windll.kernel32
        self._user32.GetClipboardData.restype = wintypes.HANDLE
        self._kernel32.GlobalLock.restype = wintypes.LPVOID
        self._kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        self._kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        self._kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        self._kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self._user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

    def counter(self) -> int:
        return int(self._user32.GetClipboardSequenceNumber())

    def read(self) -> Optional[str]:
        # The game may still hold the clipboard right after the copy.
        for _ in range(5):
            if self._user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            return None
        try:
            handle = self._user32.GetClipboardData(self.CF_UNICODETEXT)
            if not handle:
                return None
            pointer = self._kernel32.GlobalLock(handle)
            if not pointer:
                return None
            try:
                return self._ctypes.wstring_at(pointer)
            finally:
                self._kernel32.GlobalUnlock(handle)
        finally:
            self._user32.CloseClipboard()

    def write(self, text: str) -> None:
        data = self._ctypes.create_unicode_buffer(text)
        size = self._ctypes.sizeof(data)
        for _ in range(5):
            if self._user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            raise OSError("The clipboard is busy.")
        try:
            self._user32.EmptyClipboard()
            handle = self._kernel32.GlobalAlloc(self.GMEM_MOVEABLE, size)
            pointer = self._kernel32.GlobalLock(handle)
            self._ctypes.memmove(pointer, data, size)
            self._kernel32.GlobalUnlock(handle)
            # The clipboard owns the memory from here on.
            if not self._user32.SetClipboardData(self.CF_UNICODETEXT, handle):
                raise OSError("Could not set the clipboard.")
        finally:
            self._user32.CloseClipboard()


def _linux_write(text: str) -> None:
    """wl-copy (Wayland) or xclip/xsel (X11); they stay in the background to
    serve the clipboard."""
    if shutil.which("wl-copy"):
        command = ["wl-copy"]
    elif shutil.which("xclip"):
        command = ["xclip", "-selection", "clipboard"]
    elif shutil.which("xsel"):
        command = ["xsel", "--clipboard", "--input"]
    else:
        raise OSError("Copying needs wl-clipboard (Wayland) or xclip (X11).")
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )  # fmt: skip
    process.stdin.write(text.encode("utf-8"))
    process.stdin.close()


def _backend():
    system = platform.system()
    try:
        if system == "Darwin":
            return _MacClipboard()
        if system == "Windows":
            return _WindowsClipboard()
    except Exception:
        return None
    return None


class ClipboardWatcher:
    def __init__(
        self,
        may_read: Callable[[], bool],
        on_text: Callable[[str], None],
        log: Callable[[str], None] = lambda _: None,
        backend=None,
    ):
        self._may_read = may_read
        self._on_text = on_text
        self._log = log
        self._backend = backend if backend is not None else _backend()
        self._stop: Optional[threading.Event] = None

    @property
    def supported(self) -> bool:
        return self._backend is not None

    @property
    def running(self) -> bool:
        return self._stop is not None

    def start(self) -> None:
        if self._stop is not None or self._backend is None:
            return
        self._stop = threading.Event()
        threading.Thread(
            target=self._run, args=(self._stop,), name="poe2-clipboard", daemon=True
        ).start()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop.set()
            self._stop = None

    def write(self, text: str) -> None:
        """Puts our own text on the clipboard; the watcher skips that change.
        Raises OSError when the clipboard can't be written."""
        backend = self._backend
        if backend is None:
            if platform.system() == "Linux":
                _linux_write(text)
                return
            raise OSError("Copying is not supported here.")
        try:
            backend.write(text)
        except OSError:
            raise
        except Exception as error:
            raise OSError(f"Could not copy: {error}") from error
        try:
            self._seen = backend.counter()
        except Exception:
            pass

    def _run(self, stop: threading.Event) -> None:
        try:
            self._seen = self._backend.counter()
        except Exception:
            self._seen = None
        while not stop.wait(POLL_SECONDS):
            try:
                self.poll_once()
            except Exception as error:  # One bad look must not end the watcher.
                self._log(f"clipboard: {error!r}")

    _seen: Optional[int] = None

    def poll_once(self) -> bool:
        """One look. True when the clipboard was read: only when its counter
        moved since the last look and `may_read()` is true then."""
        counter = self._backend.counter()
        if counter == self._seen:
            return False
        self._seen = counter
        if not self._may_read():
            return False
        text = self._backend.read()
        if text:
            self._on_text(text)
        return True
