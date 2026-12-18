"""The clipboard is read once per change, and only while the game or the overlay
is in front."""

from services.poe2.clipboard_watcher import ClipboardWatcher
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
