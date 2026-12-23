"""Explicit setup for selected, installed environments. Never read or return a secret for preview, and never log
one: the log says only that a passphrase is set and how long it is."""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import tempfile

from api.enums import LogType
from services.printr import Printr
from services.star_citizen.game_folder import ENVIRONMENTS

printr = Printr()

KEYS = (
    "server.game.telemetry.enabled",
    "server.game.telemetry.passphrase",
    "server.game.telemetry.trigger.actions.enabled",
)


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


def updated(original: bytes, passphrase: str, actions: bool) -> bytes:
    """Preserve unrelated bytes, comments, BOM and the local newline convention. Actions are always written,
    on or off, so switching them off in Wingman switches them off in the game too."""
    keys = {
        b"server.game.telemetry.enabled": b"1",
        b"server.game.telemetry.passphrase": passphrase.encode("ascii"),
        b"server.game.telemetry.trigger.actions.enabled": b"1" if actions else b"0",
    }
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    bom = b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b""
    lines = []
    for line in original[len(bom) :].splitlines(keepends=True):
        if line.partition(b"=")[0].strip().lower() not in keys or b"=" not in line:
            lines.append(line)
    if lines and not lines[-1].endswith(b"\n"):
        lines.append(newline)
    return bom + b"".join(lines + [k + b" = " + v + newline for k, v in keys.items()])


def valid_passphrase(value: str) -> bool:
    """What the game takes: 1 to 128 printable ASCII characters."""
    return 0 < len(value or "") <= 128 and all(" " <= c <= "~" for c in value)


def set_up_in(folder: str, passphrase: str) -> list[str]:
    """The game versions whose user.cfg switches telemetry on with this passphrase: there the game will answer
    Wingman once it runs, so the settings need not ask for anything. Never raises."""
    if not folder or not valid_passphrase(passphrase):
        return []
    found = []
    for env in ENVIRONMENTS:
        try:
            text = (Path(folder) / env / "user.cfg").read_bytes()
        except OSError:
            continue
        values = {}
        for line in text.splitlines():
            key, equals, value = line.partition(b"=")
            if equals:
                values[key.strip().lower().lstrip(b"\xef\xbb\xbf")] = value.strip()
        if (values.get(b"server.game.telemetry.enabled") == b"1"
                and values.get(b"server.game.telemetry.passphrase") == passphrase.encode("ascii")):
            found.append(env)
    return found


class OnlyLinks(ValueError):
    """Every chosen game version is a link; the text says which, for the player."""


class Setup:
    def __init__(self, folder: str, environments: list[str], actions: bool, passphrase: str = ""):
        """`passphrase`: the one Wingman already has (typed in or set up before), kept so a game that has it
        goes on working; a new one when there is none. A version whose folder or user.cfg is a link is left out
        (`linked`): Wingman does not write outside the game folder."""
        if not folder or not environments or not set(environments) <= set(ENVIRONMENTS):
            raise ValueError("Select installed environments")
        self.paths = []
        self.linked = {}
        self.saved = {}
        self.actions = actions
        self.secret = passphrase if valid_passphrase(passphrase) else secrets.token_hex(32)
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
            content = updated(original or b"", self.secret, self.actions)
            if original == content:
                _log(f"{env}: {path} holds the settings already, unchanged")
                continue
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
                f"{KEYS[0]} = 1, {KEYS[1]} set ({len(self.secret)} characters), "
                f"{KEYS[2]} = {1 if self.actions else 0}"
            )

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
