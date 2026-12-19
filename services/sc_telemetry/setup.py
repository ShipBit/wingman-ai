"""Explicit setup for selected, installed environments. Never read or return a secret for preview."""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import tempfile

from services.star_citizen.game_folder import ENVIRONMENTS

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


class Setup:
    def __init__(self, folder: str, environments: list[str], actions: bool, passphrase: str = ""):
        """`passphrase`: the one Wingman already has (typed in or set up before), kept so a game that has it
        goes on working; a new one when there is none."""
        if not folder or not environments or not set(environments) <= set(ENVIRONMENTS):
            raise ValueError("Select installed environments")
        self.paths = []
        self.saved = {}
        self.actions = actions
        self.secret = passphrase if valid_passphrase(passphrase) else secrets.token_hex(32)
        for env in dict.fromkeys(environments):
            directory = Path(folder) / env
            path = directory / "user.cfg"
            if not directory.is_dir() or directory.is_symlink() or path.is_symlink():
                raise ValueError("Invalid game folder")
            self.paths.append(path)

    def write(self):
        for path in self.paths:
            original = path.read_bytes() if path.exists() else None
            # One backup per folder: the file as it was before Wingman first changed it. A new one on every
            # setup would pile up copies of old passphrases in the game folder.
            backup = path.with_name(BACKUP_NAME)
            if original is not None and not backup.exists():
                _replace(backup, original)
            _replace(path, updated(original or b"", self.secret, self.actions))
            self.saved[path] = original

    def rollback(self):
        for path, original in self.saved.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                _replace(path, original)
