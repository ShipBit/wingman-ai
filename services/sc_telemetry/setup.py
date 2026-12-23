"""Explicit setup for selected, installed environments. Never read or return a secret for preview, and never log
one: the log says only that a passphrase is set and how long it is."""

from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import tempfile

from api.enums import LogType
from services.printr import Printr
from services.sc_telemetry import game_settings
from services.sc_telemetry.game_settings import ACTIONS, ENABLED, PASSPHRASE, valid_passphrase
from services.star_citizen.game_folder import ENVIRONMENTS

printr = Printr()


def _log(message: str, color: LogType = LogType.INFO) -> None:
    printr.print(f"[SC Telemetry setup] {message}", color=color, server_only=True)

BACKUP_NAME = "user.cfg.before-wingman.bak"


def _replace(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def updated(original: bytes, changes: dict[str, str]) -> bytes:
    """The user.cfg with these settings. Preserves unrelated bytes, comments, BOM and the local newline convention."""
    if not changes:
        return original
    keys = {key.encode("ascii"): value.encode("ascii") for key, value in changes.items()}
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    bom = b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b""
    lines = []
    for line in original[len(bom) :].splitlines(keepends=True):
        if line.partition(b"=")[0].strip().lower() not in keys or b"=" not in line:
            lines.append(line)
    if lines and not lines[-1].endswith(b"\n"):
        lines.append(newline)
    return bom + b"".join(lines + [k + b" = " + v + newline for k, v in keys.items()])


def without(original: bytes, key: str) -> bytes:
    """The user.cfg without this setting, every other byte as it was."""
    name = key.encode("ascii")
    return b"".join(
        line for line in original.splitlines(keepends=True)
        if b"=" not in line or line.partition(b"=")[0].removeprefix(b"\xef\xbb\xbf").strip().lower() != name
    )


def set_up_in(folder: str) -> list[str]:
    """The game versions that have telemetry on and a passphrase Wingman can read: there the game will answer once
    it runs, so the settings need not ask for anything. Never raises."""
    return [env for env in ENVIRONMENTS if game_settings.read(folder, env).ready]


def _own_passphrase(path: Path, content: bytes, passphrase: str) -> bool:
    """Whether Wingman put this passphrase into the user.cfg and not the player: it looks like the ones Wingman
    makes, it was not there before Wingman's first change, or the file holds nothing but what Wingman writes."""
    if re.fullmatch(r"[0-9a-f]{64}", passphrase):
        return True
    try:
        return passphrase.encode("ascii") not in path.with_name(BACKUP_NAME).read_bytes()
    except OSError:
        pass
    keys = {line.partition(b"=")[0].strip().lower() for line in content.splitlines() if line.strip()}
    return keys <= {key.encode("ascii") for key in (ENABLED, PASSPHRASE, ACTIONS)}


def release_passphrase(folder: str) -> list[str]:
    """Takes Wingman's passphrase out of user.cfg again once the game has saved one in the profile. The game copies
    user.cfg over the profile at every start, so a line that stays there undoes "Regenerate" each time. The game
    goes on with the one in the profile. A line of the player's own stays. Returns the versions; never raises."""
    released = []
    for env in ENVIRONMENTS if folder else ():
        path = Path(folder) / env / "user.cfg"
        try:
            if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
                continue
            content = path.read_bytes()
            set_by_file, saved = game_settings.passphrase_sources(folder, env)
            # One the game does not take (umlauts) is not Wingman's either.
            if not valid_passphrase(set_by_file) or saved is None or not _own_passphrase(path, content, set_by_file):
                continue
            passphrase, changed_at = saved
            # Another one in an older profile: the game has not started since Wingman wrote user.cfg.
            if passphrase != set_by_file and changed_at <= path.stat().st_mtime:
                continue
            _replace(path, without(content, PASSPHRASE))
            released.append(env)
        except OSError as error:
            _log(f"{env}: the passphrase stays in user.cfg: {error!r}", LogType.WARNING)
    if released:
        _log(f"{', '.join(released)}: the game has saved the passphrase, so it is out of user.cfg again")
    return released


class OnlyLinks(ValueError):
    """Every chosen game version is a link; the text says which, for the player."""


class Setup:
    def __init__(self, folder: str, environments: list[str], actions: bool, passphrase: str = ""):
        """Switches telemetry on where it is off. A passphrase the game has always stays, because other tools use it
        too. A version without one gets that of another version, else `passphrase` (the one Wingman has), else a new
        one. `actions` are only ever switched on: off, they would stop working for other tools as well, and Wingman
        sends none without the player's permission anyway. A version whose folder or user.cfg is a link is left out
        (`linked`): Wingman does not write outside the game folder."""
        if not folder or not environments or not set(environments) <= set(ENVIRONMENTS):
            raise ValueError("Select installed environments")
        self.paths = []
        self.linked = {}
        self.saved = {}
        self.actions = actions
        self.folder = folder
        known = game_settings.passphrases(folder) or [passphrase]
        self.secret = known[0] if valid_passphrase(known[0]) else secrets.token_hex(32)
        """The passphrase for the versions that have none."""
        for env in dict.fromkeys(environments):
            directory = Path(folder) / env
            path = directory / "user.cfg"
            if not directory.is_dir():
                raise ValueError("Invalid game folder")
            if directory.is_symlink():
                self.linked[env] = f"the folder {env} is a link"
            elif path.is_symlink():
                self.linked[env] = f"the user.cfg in {env} is a link"
            else:
                self.paths.append(path)
        if not self.paths:
            raise OnlyLinks("; ".join(self.linked.values()))

    def write(self):
        """Writes each user.cfg that does not hold the settings yet. A file that does stays untouched: setting up
        again (a retry, a second client) changes nothing in a game that is set up."""
        for path in self.paths:
            env = path.parent.name
            original = path.read_bytes() if path.exists() else None
            changes = self._missing(env)
            if not changes:
                _log(f"{env}: set up already, unchanged")
                continue
            content = updated(original or b"", changes)
            # One backup per folder: the file as it was before Wingman first changed it. A new one on every
            # setup would pile up copies of old passphrases in the game folder.
            backup = path.with_name(BACKUP_NAME)
            backed_up = original is not None and not backup.exists()
            if backed_up:
                _replace(backup, original)
            self.saved[path] = original
            _replace(path, content)
            _log(
                f"{env}: wrote {path} ({'new file' if original is None else 'updated'}; "
                f"backup {'created' if backed_up else 'kept' if backup.exists() else 'none, there was no file'}): "
                + ", ".join(f"{key} {'set' if key == PASSPHRASE else '= ' + value}" for key, value in changes.items())
                + ("" if PASSPHRASE in changes else "; the game's own passphrase stays")
            )

    def _missing(self, environment: str) -> dict[str, str]:
        """What this version still needs."""
        game = game_settings.read(self.folder, environment)
        changes = {}
        if not game.enabled:
            changes[ENABLED] = "1"
        if not game.passphrases:
            changes[PASSPHRASE] = self.secret
        if self.actions and not game.actions:
            changes[ACTIONS] = "1"
        return changes

    def run(self):
        """write(), undone as a whole when one file fails: no game version is left half set up."""
        try:
            self.write()
        except OSError as error:
            _log(f"writing failed: {error!r}; restoring {len(self.saved)} file(s)", LogType.ERROR)
            self.rollback()
            raise

    def rollback(self):
        for path, original in self.saved.items():
            try:
                if original is None:
                    path.unlink(missing_ok=True)
                else:
                    _replace(path, original)
                _log(f"{path.parent.name}: restored {path}")
            except OSError as error:
                _log(f"{path.parent.name}: cannot restore {path}: {error!r}", LogType.ERROR)
        self.saved = {}
