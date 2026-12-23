"""What each installed game version says about Game Telemetry: whether it is on, and its passphrase.

The game keeps both in two places. The options menu saves them in the player's profile
(`USER/Client/<n>/Profiles/default/attributes.xml`), and `user.cfg` can set the same variables by hand: the game copies
that over the profile at every start. The game makes
a passphrase of its own the first time Game Telemetry is switched on, and every other tool uses that one, so Wingman
reads it instead of making another. Read only, and nothing here is ever logged."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree

from services.star_citizen.game_folder import ENVIRONMENTS

ENABLED = "server.game.telemetry.enabled"
PASSPHRASE = "server.game.telemetry.passphrase"
ACTIONS = "server.game.telemetry.trigger.actions.enabled"

PROFILE_NAMES = {
    "GameTelemetryEnabled": ENABLED,
    "GameTelemetryPassphrase": PASSPHRASE,
    "GameTelemetryTriggerActions": ACTIONS,
}
"""The profile's names for the same settings."""


@dataclass(frozen=True)
class GameTelemetry:
    """One game version. What user.cfg sets counts before the profile."""

    enabled: bool = False
    actions: bool = False
    passphrases: tuple[str, ...] = ()
    """Every usable one, user.cfg's first, then the newest profile's. Mostly one; two when the files disagree."""

    @property
    def ready(self) -> bool:
        """The game will answer a tool that reads its passphrase from here."""
        return self.enabled and bool(self.passphrases)


def valid_passphrase(value: str) -> bool:
    """What the game takes: 1 to 128 printable ASCII characters."""
    return 0 < len(value or "") <= 128 and all(" " <= c <= "~" for c in value)


def read(folder: str, environment: str) -> GameTelemetry:
    """Never raises: a file that is missing or broken says nothing."""
    if not folder:
        return GameTelemetry()
    root = Path(folder) / environment
    sources = [_settings(root / "user.cfg"), *(_settings(path) for path in _profiles(root))]

    def first(key: str) -> str:
        return next((source[key] for source in sources if key in source), "")

    passphrases = [source.get(PASSPHRASE, "") for source in sources]
    return GameTelemetry(
        enabled=first(ENABLED) == "1",
        actions=first(ACTIONS) == "1",
        passphrases=tuple(dict.fromkeys(p for p in passphrases if valid_passphrase(p))),
    )


def passphrase_sources(folder: str, environment: str) -> tuple[str, tuple[str, float] | None]:
    """The passphrase in user.cfg ("" when there is none), and the newest profile's with the time it was saved."""
    root = Path(folder) / environment
    for path in _profiles(root):
        saved = _settings(path).get(PASSPHRASE, "")
        if valid_passphrase(saved):
            return _settings(root / "user.cfg").get(PASSPHRASE, ""), (saved, path.stat().st_mtime)
    return _settings(root / "user.cfg").get(PASSPHRASE, ""), None


def passphrases(folder: str) -> list[str]:
    """The passphrases of every installed version, the one played last first: LIVE and PTU can have their own."""
    if not folder:
        return []

    def played(environment: str) -> float:
        try:
            return (Path(folder) / environment / "Game.log").stat().st_mtime
        except OSError:
            return 0.0

    found = [p for env in sorted(ENVIRONMENTS, key=played, reverse=True) for p in read(folder, env).passphrases]
    return list(dict.fromkeys(found))


def _child(folder: Path, name: str) -> Path | None:
    """Without minding upper and lower case: under Wine the game's folders are spelled either way."""
    try:
        return next((entry for entry in folder.iterdir() if entry.name.lower() == name.lower()), None)
    except OSError:
        return None


def _profiles(root: Path) -> list[Path]:
    """The attributes.xml of every client folder, the newest first."""
    user = _child(root, "USER")
    clients = _child(user, "Client") if user else None
    try:
        folders = list(clients.iterdir()) if clients else []
    except OSError:
        return []
    found = []
    for path in folders:
        for name in ("Profiles", "default", "attributes.xml"):
            path = _child(path, name) if path else None
        if path is None:
            continue
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            continue
    return [path for _, path in sorted(found, key=lambda entry: entry[0], reverse=True)]


def _settings(path: Path) -> dict[str, str]:
    try:
        stat = path.stat()
        return _parsed(path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {}


@lru_cache(maxsize=32)
def _parsed(path: Path, _modified: int, _size: int) -> dict[str, str]:
    """Kept until the file changes: the status asks every second."""
    content = path.read_bytes()
    return _from_profile(content) if path.suffix.lower() == ".xml" else _from_user_cfg(content)


def _from_user_cfg(content: bytes) -> dict[str, str]:
    values = {}
    for line in content.decode("utf-8-sig", errors="replace").splitlines():
        key, equals, value = line.partition("=")
        if equals and key.strip().lower() in (ENABLED, PASSPHRASE, ACTIONS):
            values[key.strip().lower()] = value.strip()
    return values


def _from_profile(content: bytes) -> dict[str, str]:
    try:
        root = ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError, LookupError):
        return {}
    return {
        PROFILE_NAMES[row.get("name")]: (row.get("value") or "").strip()
        for row in root.iter("Attr")
        if row.get("name") in PROFILE_NAMES
    }
