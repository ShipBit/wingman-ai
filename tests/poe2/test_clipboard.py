"""The clipboard is read once per change, and only while the game or the overlay
is in front."""

import subprocess

from services.poe2.clipboard_watcher import ClipboardWatcher, _LinuxClipboard, _linux_read_command
from services.poe2.game_focus import FrontWindow, is_game, is_overlay


class FakeClipboard:
    def __init__(self):
        self.count = 1
        self.text = "Item Class: Rings"
        self.reads = 0

    def counter(self):
        return self.count

    def read(self):
        self.reads += 1
        return self.text


def test_reads_once_per_change_and_only_over_the_game():
    clipboard = FakeClipboard()
    in_front = {"game": True}
    seen = []
    watcher = ClipboardWatcher(lambda: in_front["game"], seen.append, backend=clipboard)
    watcher._seen = clipboard.counter()
    assert not watcher.poll_once()  # nothing changed
    clipboard.count += 1
    assert watcher.poll_once()
    assert not watcher.poll_once()  # the same copy is not read twice
    assert clipboard.reads == 1 and seen == ["Item Class: Rings"]

    in_front["game"] = False
    clipboard.count += 1  # copied in another app
    assert not watcher.poll_once()
    in_front["game"] = True
    assert not watcher.poll_once()  # that copy stays unread when the game comes back
    assert clipboard.reads == 1


def test_unsupported_platform_does_nothing():
    watcher = ClipboardWatcher(lambda: True, lambda _: None, backend=None)
    watcher._backend = None
    watcher.start()
    assert not watcher.supported and not watcher.running


def test_game_and_overlay_windows():
    assert is_game(FrontWindow(owner="Path of Exile 2"))
    assert is_game(FrontWindow(owner="PathOfExileSteam.exe", title="Path of Exile 2"))
    assert is_game(FrontWindow(owner="steam_app_2694490"))
    assert is_game(FrontWindow(owner="x", bundle_id="com.GGG.PathOfExile2"))
    assert not is_game(FrontWindow(owner="Safari", title="Path of Building"))
    assert is_overlay(FrontWindow(owner="Wingman AI"))
    assert not is_game(None) and not is_overlay(None)


def test_our_own_text_is_skipped_when_its_change_comes_late():
    """wl-copy sets the clipboard asynchronously: the change can show after
    write() marked the counter as seen."""

    class LateClipboard(FakeClipboard):
        def write(self, text):
            self.text = text  # the counter moves only later

    clipboard = LateClipboard()
    seen = []
    watcher = ClipboardWatcher(lambda: True, seen.append, backend=clipboard)
    watcher._seen = clipboard.counter()
    watcher.write('"rare|magic"')
    clipboard.count += 1  # wl-copy got there
    assert watcher.poll_once() and seen == []
    clipboard.text = "Item Class: Rings"
    clipboard.count += 1  # then an item copied in game
    assert watcher.poll_once() and seen == ["Item Class: Rings"]


def test_linux_read_command():
    tools = {"wl-paste", "xclip", "xsel"}

    def which(*installed):
        return lambda name: f"/usr/bin/{name}" if name in installed else None

    wayland = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}
    assert _linux_read_command(wayland, which(*tools)) == ["wl-paste", "-n"]
    assert _linux_read_command({"DISPLAY": ":0"}, which(*tools)) == ["xclip", "-selection", "clipboard", "-o"]
    assert _linux_read_command(wayland, which("xsel")) == ["xsel", "--clipboard", "--output"]
    assert _linux_read_command(wayland, which()) is None


def test_linux_clipboard_reads_only_text(monkeypatch):
    monkeypatch.setattr(
        "services.poe2.clipboard_watcher._linux_read_command", lambda: ["wl-paste", "-n"]
    )
    calls = []
    outputs = iter([(0, "Item Class: Rings".encode()), (1, b""), (0, b"\x89PNG\xff")])

    def run(command, **kwargs):
        calls.append(command)
        code, out = next(outputs)
        return subprocess.CompletedProcess(command, code, out, b"")

    clipboard = _LinuxClipboard(counter=lambda: 7, run=run)
    assert clipboard.counter() == 7
    assert clipboard.read() == "Item Class: Rings"
    assert clipboard.read() is None  # empty clipboard
    assert clipboard.read() is None  # an image
    assert calls == [["wl-paste", "-n"]] * 3

    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    assert _LinuxClipboard(counter=lambda: 0, run=slow).read() is None


def test_linux_without_x_display_is_unsupported(monkeypatch):
    monkeypatch.setattr("services.poe2.clipboard_watcher.platform.system", lambda: "Linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    logged = []
    watcher = ClipboardWatcher(lambda: True, lambda _: None, logged.append)
    assert not watcher.supported
    assert len(logged) == 1 and "DISPLAY" in logged[0]
