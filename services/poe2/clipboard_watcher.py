"""Items copied in game (Ctrl/Cmd+C over an item).

GGG's rule: read the clipboard once per change and only while the game or our
overlay is in front. So the watcher only polls the clipboard's change counter,
which reveals nothing, and reads the text once when the counter moved while
`may_read()` says yes. Other apps' copies are never read.

macOS: NSPasteboard's changeCount (pyobjc). Windows: GetClipboardSequenceNumber
(ctypes). Linux: XFixes selection-owner events on CLIPBOARD (ctypes, libX11 and
libXfixes) count the changes without reading them; KWin and other compositors
sync the Wayland clipboard to XWayland, so Wayland copies count too. The text
then comes from `wl-paste -n` (Wayland) or xclip/xsel (X11). Without an X
display (pure Wayland, no XWayland) the watcher does nothing (`supported` is
False) and says why in the log once. Never `wl-paste --watch`: it hands over
every copy's content.

`ClipboardWatcher.write` puts text of ours on the clipboard (the vendor search
string) and marks that change as seen, so the watcher never reads it back. It
also remembers the text: wl-copy sets the clipboard asynchronously, so its
change can arrive after `write` returned, and the watcher then skips it.
"""

from __future__ import annotations

import os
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


def _linux_read_command(env=None, which=shutil.which) -> Optional[list[str]]:
    """The command that prints the clipboard's text: wl-paste on Wayland, else
    xclip or xsel. None when none is installed."""
    env = os.environ if env is None else env
    if env.get("WAYLAND_DISPLAY") and which("wl-paste"):
        return ["wl-paste", "-n"]
    if which("xclip"):
        return ["xclip", "-selection", "clipboard", "-o"]
    if which("xsel"):
        return ["xsel", "--clipboard", "--output"]
    return None


class _XFixesCounter:
    """Counts new owners of the CLIPBOARD selection (XFixes), without reading
    it. Works on X11 and, through XWayland, on Wayland desktops that sync the
    clipboard to X (KWin, Mutter)."""

    SET_SELECTION_OWNER_NOTIFY_MASK = 1

    def __init__(self):
        import ctypes  # pylint: disable=import-outside-toplevel
        import ctypes.util  # pylint: disable=import-outside-toplevel

        if not os.environ.get("DISPLAY"):
            raise OSError("no X display (DISPLAY is not set; XWayland is needed on Wayland)")
        names = {lib: ctypes.util.find_library(lib) for lib in ("X11", "Xfixes")}
        missing = [f"lib{lib}" for lib, path in names.items() if not path]
        if missing:
            raise OSError(f"{' and '.join(missing)} not found")
        x11 = ctypes.CDLL(names["X11"])
        xfixes = ctypes.CDLL(names["Xfixes"])
        display_p, window, atom = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong
        x11.XOpenDisplay.restype = display_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XDefaultRootWindow.restype = window
        x11.XDefaultRootWindow.argtypes = [display_p]
        x11.XInternAtom.restype = atom
        x11.XInternAtom.argtypes = [display_p, ctypes.c_char_p, ctypes.c_int]
        x11.XPending.restype = ctypes.c_int
        x11.XPending.argtypes = [display_p]
        x11.XNextEvent.argtypes = [display_p, ctypes.c_void_p]
        x11.XFlush.argtypes = [display_p]
        x11.XCloseDisplay.argtypes = [display_p]
        int_p = ctypes.POINTER(ctypes.c_int)
        xfixes.XFixesQueryExtension.restype = ctypes.c_int
        xfixes.XFixesQueryExtension.argtypes = [display_p, int_p, int_p]
        xfixes.XFixesQueryVersion.restype = ctypes.c_int
        xfixes.XFixesQueryVersion.argtypes = [display_p, int_p, int_p]
        xfixes.XFixesSelectSelectionInput.argtypes = [display_p, window, atom, ctypes.c_ulong]

        display = x11.XOpenDisplay(None)
        if not display:
            raise OSError(f"cannot open the X display {os.environ.get('DISPLAY')!r}")
        first, second = ctypes.c_int(), ctypes.c_int()
        if not xfixes.XFixesQueryExtension(display, ctypes.byref(first), ctypes.byref(second)):
            x11.XCloseDisplay(display)
            raise OSError("the X server has no XFixes extension")
        # XFixes wants the version negotiated before its requests.
        first.value, second.value = 5, 0
        xfixes.XFixesQueryVersion(display, ctypes.byref(first), ctypes.byref(second))
        clipboard = x11.XInternAtom(display, b"CLIPBOARD", 0)
        xfixes.XFixesSelectSelectionInput(
            display, x11.XDefaultRootWindow(display), clipboard, self.SET_SELECTION_OWNER_NOTIFY_MASK
        )
        x11.XFlush(display)
        self._x11 = x11
        self._display = display
        self._event = ctypes.create_string_buffer(256)  # XEvent is 192 bytes on 64-bit
        self._count = 0
        self._lock = threading.Lock()  # the watcher's thread and write() both ask

    def __call__(self) -> int:
        with self._lock:
            while self._x11.XPending(self._display) > 0:
                self._x11.XNextEvent(self._display, self._event)
                self._count += 1
            return self._count


class _LinuxClipboard:
    """XFixes says when CLIPBOARD has a new owner without reading it; the text
    comes from wl-paste (Wayland) or xclip/xsel (X11), only when asked."""

    READ_TIMEOUT = 1.0

    def __init__(self, counter: Optional[Callable[[], int]] = None, run=subprocess.run):
        self._counter = counter if counter is not None else _XFixesCounter()
        self._run = run

    def counter(self) -> int:
        return int(self._counter())

    def read(self) -> Optional[str]:
        command = _linux_read_command()
        if command is None:
            raise OSError("Reading the clipboard needs wl-clipboard (Wayland) or xclip (X11).")
        try:
            result = self._run(
                command, capture_output=True, timeout=self.READ_TIMEOUT, check=False, stdin=subprocess.DEVNULL
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            return None
        if result.returncode != 0 or not result.stdout:
            return None  # empty clipboard
        try:
            return result.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return None  # not text (an image)

    def write(self, text: str) -> None:
        _linux_write(text)


def _backend(log: Callable[[str], None] = lambda _: None):
    system = platform.system()
    try:
        if system == "Darwin":
            return _MacClipboard()
        if system == "Windows":
            return _WindowsClipboard()
        if system == "Linux":
            return _LinuxClipboard()
    except Exception as error:
        if system == "Linux":
            log(f"clipboard: copied items are not read on this desktop: {error}")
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
        self._backend = backend if backend is not None else _backend(log)
        self._stop: Optional[threading.Event] = None
        self._written: Optional[str] = None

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
        # Its change may only show after this (wl-copy is asynchronous).
        self._written = text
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
        if text and text != self._written:
            self._on_text(text)
        return True
