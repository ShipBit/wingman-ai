"""The game's Client.txt: area, level-ups and trade whispers.

Client.txt is the only file of the game installation GGG allows tools to
read; the user switches this on in the PoE2 settings and is told about it.
Nothing else of the game's folders is ever opened, not even listed: Steam's own
libraryfolders.vdf (outside the game) tells where Steam libraries are.
"""

from __future__ import annotations

import os
import platform
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

POLL_SECONDS = 0.75
RESCAN_SECONDS = 30.0
PRIME_BYTES = 400_000
"""On start, the end of the log is read once for the current area and level."""

_WHISPER = re.compile(r"\] @(From|To) (?:<[^>]*> )?([^:]+): (.*)$")
_AREA = re.compile(r'Generating level (\d+) area "([^"]+)"')
_LEVEL = re.compile(r"\] : (\S+) \(([^)]+)\) is now level (\d+)")
_STEAM_LIBRARY = re.compile(r'"path"\s+"([^"]+)"')


@dataclass(frozen=True)
class LogEvent:
    type: str
    """"whisper_from", "whisper_to", "area", "level_up", "trade_accepted"."""
    name: str = ""
    """Whisper partner or character name."""
    message: str = ""
    character_class: str = ""
    area: str = ""
    level: int = 0


def parse_line(line: str) -> Optional[LogEvent]:
    m = _WHISPER.search(line)
    if m:
        kind = "whisper_from" if m.group(1) == "From" else "whisper_to"
        return LogEvent(type=kind, name=m.group(2), message=m.group(3))
    m = _AREA.search(line)
    if m:
        return LogEvent(type="area", area=m.group(2), level=int(m.group(1)))
    m = _LEVEL.search(line)
    if m:
        return LogEvent(
            type="level_up", name=m.group(1), character_class=m.group(2), level=int(m.group(3))
        )
    if line.endswith("] : Trade accepted."):
        return LogEvent(type="trade_accepted")
    return None


def is_trade_request(message: str) -> bool:
    """Someone wants to buy ("Hi, I would like to buy your ...")."""
    m = message.lower()
    return (
        "would like to buy your" in m
        or ("möchte" in m and "kaufen" in m)
        or "wtb" in m
        or "i'd like to buy your" in m
    )


# --- where the log is -----------------------------------------------------------


def _steam_roots() -> list[Path]:
    home = Path.home()
    system = platform.system()
    roots: list[Path] = []
    if system == "Darwin":
        roots.append(home / "Library/Application Support/Steam")
    elif system == "Windows":
        try:
            import winreg  # pylint: disable=import-outside-toplevel

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                roots.append(Path(winreg.QueryValueEx(key, "SteamPath")[0]))
        except OSError:
            pass
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                roots.append(Path(os.environ[env]) / "Steam")
    else:
        roots += [
            home / ".steam/steam",
            home / ".local/share/Steam",
            home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        ]
    # Every Steam library, from Steam's own list.
    libraries: list[Path] = []
    for root in roots:
        libraries.append(root)
        try:
            text = (root / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        libraries += [Path(p.replace("\\\\", "\\")) for p in _STEAM_LIBRARY.findall(text)]
    seen: set[str] = set()
    unique = []
    for lib in libraries:
        if str(lib) not in seen:
            seen.add(str(lib))
            unique.append(lib)
    return unique


def candidate_paths() -> list[Path]:
    """Where Client.txt may be: Steam (macOS, Windows, Linux with Proton) and
    the standalone Windows client."""
    home = Path.home()
    paths: list[Path] = []
    for library in _steam_roots():
        game = library / "steamapps/common/Path of Exile 2"
        paths += [game / "logs/Client.txt", game / "Cache/Logs/Client.txt"]
    system = platform.system()
    if system == "Darwin":
        paths += [
            home / "Library/Application Support/Path of Exile 2/Cache/Logs/Client.txt",
            home / "Library/Application Support/Path of Exile 2/logs/Client.txt",
        ]
    elif system == "Windows":
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                paths.append(Path(os.environ[env]) / "Grinding Gear Games/Path of Exile 2/logs/Client.txt")
    return paths


def active_log(override: Optional[str] = None) -> Optional[Path]:
    """The user's choice, else the most recently written candidate."""
    if override:
        p = Path(override)
        return p if p.is_file() else None
    best: Optional[tuple[float, Path]] = None
    for p in candidate_paths():
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, p)
    return best[1] if best else None


# --- following it ----------------------------------------------------------------


class ClientLogWatcher:
    """Follows Client.txt like `tail -f` in its own thread. `on_event` runs on
    that thread."""

    def __init__(
        self,
        on_event: Callable[[LogEvent], None],
        override: Optional[str] = None,
        log: Callable[[str], None] = lambda _: None,
    ):
        self._on_event = on_event
        self._override = override
        self._log = log
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.path: Optional[Path] = None
        self.last_area: Optional[LogEvent] = None
        self.last_level: Optional[LogEvent] = None
        self.levels: dict[str, LogEvent] = {}
        """Each character's last level-up by name, the latest last."""

    def start(self) -> None:
        if self._thread:
            return
        self._stop = threading.Event()  # a stopped thread keeps its own
        self._thread = threading.Thread(
            target=self._run, args=(self._stop,), name="poe2-client-log", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Returns at once; the thread ends at its next look."""
        self._stop.set()
        self._thread = None

    def _run(self, stop: threading.Event) -> None:
        offset = 0
        partial = b""
        since_scan = RESCAN_SECONDS
        while not stop.is_set():
            try:
                since_scan += POLL_SECONDS
                if self.path is None or since_scan >= RESCAN_SECONDS:
                    since_scan = 0.0
                    # The game may switch logs (Steam vs. standalone).
                    newest = active_log(self._override)
                    if newest != self.path:
                        self.path = newest
                        partial = b""
                        offset = self._prime(newest) if newest else 0
                        if newest:
                            self._log(f"Reading {newest}")
                if self.path is not None:
                    offset, partial = self._read_new(offset, partial)
            except Exception as error:  # One bad pass must not end the watcher.
                self._log(f"Client.txt: {error!r}")
            stop.wait(POLL_SECONDS)

    def _prime(self, path: Path) -> int:
        """Reads the end once for the current area and level; returns the size."""
        try:
            size = path.stat().st_size
            with open(path, "rb") as f:
                f.seek(max(0, size - PRIME_BYTES))
                tail = f.read().decode("utf-8", errors="replace")
        except OSError:
            return 0
        self.prime_from_text(tail)
        return size

    def prime_from_text(self, text: str) -> None:
        """The last area and every character's last level-up in the tail."""
        for line in text.splitlines():
            event = parse_line(line.strip())
            if event is None:
                continue
            if event.type == "area":
                self.last_area = event
            elif event.type == "level_up":
                self._level_up(event)

    def _level_up(self, event: LogEvent) -> None:
        self.last_level = event
        self.levels.pop(event.name, None)
        self.levels[event.name] = event

    def _read_new(self, offset: int, partial: bytes) -> tuple[int, bytes]:
        try:
            size = self.path.stat().st_size
        except OSError:
            self.path = None
            return 0, b""
        if size < offset:  # rotated or truncated
            offset, partial = 0, b""
        if size == offset:
            return offset, partial
        with open(self.path, "rb") as f:
            f.seek(offset)
            data = f.read(size - offset)
        lines = (partial + data).split(b"\n")
        partial = lines.pop()
        for raw in lines:
            self.feed(raw.decode("utf-8", errors="replace"))
        return size, partial

    def feed(self, line: str) -> None:
        event = parse_line(line.strip())
        if event is None:
            return
        if event.type == "area":
            self.last_area = event
        elif event.type == "level_up":
            self._level_up(event)
        self._on_event(event)
