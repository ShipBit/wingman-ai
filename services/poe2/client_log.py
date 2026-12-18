"""The game's Client.txt: area, level-ups, trade whispers, which of the
player's characters is playing and the passive points they allocate.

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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Optional

POLL_SECONDS = 0.75
RESCAN_SECONDS = 30.0
PRIME_BYTES = 32_000_000
"""On start, the end of the log is read once (at most this much) for the
current area and the player's characters (their level-ups)."""

_WHISPER = re.compile(r"\] @(From|To) (?:<[^>]*> )?([^:]+): (.*)$")
_AREA = re.compile(r'Generating level (\d+) area "([^"]+)"')
_LEVEL = re.compile(r"\] : (\S+) \(([^)]+)\) is now level (\d+)")
_SLAIN = re.compile(r"\] : (\S+) has been slain\.$")
_PRESENCE = re.compile(r"\] : (\S+) has (joined|left) the area\.$")
_PASSIVE = re.compile(r"\] Successfully (allocated|unallocated) passive skill id: ([^,]+), name: (.*)$")
_LOGIN = re.compile(r"\] (?:Async connecting|Connected) to \S*login\.pathofexile")
_INTERESTING = re.compile(
    r"^.*(?:is now level|Generating level|has been slain|the area\.|login\.pathofexile).*$", re.M
)
"""Lines the first read of the log looks at; the rest is skipped unparsed."""
_STEAM_LIBRARY = re.compile(r'"path"\s+"([^"]+)"')


@dataclass(frozen=True)
class LogEvent:
    type: str
    """"whisper_from", "whisper_to", "area", "level_up", "trade_accepted",
    "slain" (a character died), "joined" / "left" (another player came or
    went), "login" (the game connected to the login server),
    "character": one of the player's own characters was seen (OwnCharacters),
    after the level-up or death that showed it, and "passive_allocated" /
    "passive_unallocated": the player took or refunded a passive point."""
    name: str = ""
    """Whisper partner or character name; for passives the character the
    session plays (the line names none)."""
    message: str = ""
    """The whisper; for passives the node's name as the game shows it."""
    passive_id: str = ""
    """The passive's text id ("strength37", the tree export's `id`)."""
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
    m = _SLAIN.search(line)
    if m:
        return LogEvent(type="slain", name=m.group(1))
    m = _PRESENCE.search(line)
    if m:
        return LogEvent(type=m.group(2), name=m.group(1))
    if _LOGIN.search(line):
        return LogEvent(type="login")
    m = _PASSIVE.search(line)
    if m:
        return LogEvent(type=f"passive_{m.group(1)}", passive_id=m.group(2).strip(), message=m.group(3))
    return None


_SHARED_AREA = re.compile(r"town|hideout|hub", re.I)


def is_shared_area(area_id: str) -> bool:
    """Towns ("G5_town"), hideouts ("HideoutLimestone") and hubs
    ("Abyss_Hub", "IncursionHub"): areas other players are in too."""
    return bool(_SHARED_AREA.search(area_id))


class OwnCharacters:
    """Which level-ups and deaths are the player's own character's.

    Client.txt names a character only in level-ups (": Kessa (Mercenary) is
    now level 34", the ascendancy instead of the class once there is one)
    and deaths (": Kessa has been slain."), and party members' level-ups
    are logged the same way. Logging in ("Async connecting to
    fra.login.pathofexile2.com") names no one, nor does entering an area. So:

    - a login starts a session without a known character;
    - a known character's level-up or death is the player's (a switch when
      another was playing): `known` is the store of the player's characters;
    - an unknown name's level-up is the player's only while the session has
      no character yet; later ones are other players';
    - a name that joined or left the area is another player's for the session;
    - an unknown name's level-up in a shared area (town, hideout, hub) is
      another player's: the game logs everyone's level-ups there.
    """

    def __init__(self, known: Callable[[str], bool] = lambda name: False):
        self.known = known
        self.current: Optional[str] = None
        """The character playing in this session, as far as the log showed."""
        self.others: set[str] = set()
        self.shared_area = False
        """The current area is one other players share (town, hideout, hub)."""

    def see(self, event: LogEvent) -> bool:
        """True when the event is about the player's own character."""
        if event.type == "login":
            self.current, self.others = None, set()
            return False
        if event.type == "area":
            self.shared_area = is_shared_area(event.area)
            return False
        if event.type in ("joined", "left"):
            self.others.add(event.name.casefold())
            return False
        if event.type not in ("level_up", "slain"):
            return False
        key = event.name.casefold()
        if key in self.others:
            return False
        if self.current is not None and key == self.current.casefold():
            return True
        if self.known(event.name) or (
            self.current is None and event.type == "level_up" and not self.shared_area
        ):
            self.current = event.name
            return True
        return False


@dataclass
class ScanResult:
    """The player's characters in the log's first read: the last own
    level-up of each (the latest last) and the character of the last session."""

    characters: dict[str, LogEvent]
    current: Optional[str] = None


def scan_text(text: str, known: Callable[[str], bool] = lambda name: False) -> ScanResult:
    """The player's characters in a stretch of Client.txt. A name seen as the
    player's in one session counts as known in later ones; a name that was
    only a session's first level-up, until a known character showed up in
    the same session, was another player's."""
    seen: dict[str, LogEvent] = {}
    session: list[str] = []
    """Names first seen as the player's in this session, not known before it."""

    def is_known(name: str) -> bool:
        return name.casefold() in {n.casefold() for n in seen} or known(name)

    own = OwnCharacters(is_known)
    for match in _INTERESTING.finditer(text):
        event = parse_line(match.group(0).strip())
        if event is None:
            continue
        if event.type == "login":
            session = []
        was_known = event.type == "level_up" and is_known(event.name)
        if not own.see(event):
            continue
        if event.type == "level_up":
            if not was_known:
                session.append(event.name)
            elif session and event.name not in session:
                # A known character played: the new name before it was a party member's.
                for name in session:
                    seen.pop(name, None)
                session = []
            seen.pop(event.name, None)
            seen[event.name] = event
    return ScanResult(characters=seen, current=own.current)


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
        known: Callable[[str], bool] = lambda name: False,
        on_scan: Callable[[ScanResult], None] = lambda result: None,
    ):
        """`known(name)`: the name is one of the player's characters;
        `on_scan(result)` gets the characters of the log's first read."""
        self._on_event = on_event
        self._override = override
        self._log = log
        self._known = known
        self._on_scan = on_scan
        self.own = OwnCharacters(known)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.path: Optional[Path] = None
        self.last_area: Optional[LogEvent] = None
        self.last_level: Optional[LogEvent] = None
        """The player's own last level-up."""
        self.levels: dict[str, LogEvent] = {}
        """Each character's last level-up by name, the latest last (party
        members' too)."""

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
        """Reads the end once for the current area and the player's
        characters; returns the size."""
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
        """The last area, every character's last level-up and the player's
        characters in the tail; the characters go to `on_scan`."""
        for match in _INTERESTING.finditer(text):
            event = parse_line(match.group(0).strip())
            if event is None:
                continue
            if event.type == "area":
                self.last_area = event
            elif event.type == "level_up":
                self._level_up(event)
        result = scan_text(text, self._known)
        if result.characters:
            self.last_level = list(result.characters.values())[-1]
        # Live lines go on from the session the log ended in.
        self.own.current = result.current
        self._on_scan(result)

    def _level_up(self, event: LogEvent) -> None:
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
        if event.type in ("passive_allocated", "passive_unallocated"):
            # The line names no character: it is the session's, once the log showed which.
            if self.own.current is None:
                return
            event = replace(event, name=self.own.current)
        if event.type == "area":
            self.last_area = event
        elif event.type == "level_up":
            self._level_up(event)
        own = self.own.see(event)
        if own and event.type == "level_up":
            self.last_level = event
        self._on_event(event)
        if own:
            self._on_event(
                LogEvent(type="character", name=event.name, character_class=event.character_class, level=event.level)
            )
