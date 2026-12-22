"""The player's cockpits, kept by Core so every screen shows the same ones.

The client makes, edits and reads them (its src/lib/Telemetry/skin); Core only keeps the document and hands it to
whoever shows a cockpit: the app, a window of its own, a tablet's browser or an OBS browser source. The
document is the client's and opaque here.

Several screens may change it, so every write names the revision it started from. One that is behind is refused
(`Conflict`); the client takes the newer document, puts its change on top and writes again. The live view carries
the revision (`ScTelemetryLive.library_revision`), so an open cockpit sees a change without asking for the document.
"""

import json
import os
import threading
import time
from typing import Optional

from api.enums import LogType
from services.file import get_users_dir
from services.printr import Printr

MAX_BYTES = 32 * 1024 * 1024
"""Far beyond any real library (a skin is at most a few hundred KB); keeps a broken client from filling the disk."""


class Conflict(Exception):
    """The document changed since the revision the write started from."""


class TooLarge(Exception):
    """The document is larger than MAX_BYTES."""


class CockpitLibrary:
    def __init__(self, folder: Optional[str] = None):
        # Not versioned, like custom skills: cockpits stay across updates.
        self._path = os.path.join(folder or os.path.join(get_users_dir(), "cockpits"), "library.json")
        self._lock = threading.Lock()
        self._revision = 0
        self._data: Optional[dict] = None
        self._read()

    @property
    def revision(self) -> int:
        """0 before the first write."""
        return self._revision

    def get(self) -> tuple[int, Optional[dict]]:
        with self._lock:
            return self._revision, self._data

    def put(self, data: dict, base_revision: int) -> int:
        """Replaces the document; returns its new revision."""
        with self._lock:
            if base_revision != self._revision:
                raise Conflict()
            revision = self._revision + 1
            text = json.dumps({"revision": revision, "data": data}, ensure_ascii=False, separators=(",", ":"))
            if len(text.encode("utf-8")) > MAX_BYTES:
                raise TooLarge()
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            # Whole or not at all: a crash while writing leaves the earlier document.
            temporary = f"{self._path}.tmp"
            with open(temporary, "w", encoding="utf-8") as file:
                file.write(text)
            os.replace(temporary, self._path)
            self._revision, self._data = revision, data
            return revision

    def _read(self) -> None:
        try:
            with open(self._path, "r", encoding="utf-8") as file:
                kept = json.load(file)
            revision, data = kept["revision"], kept["data"]
            if not isinstance(revision, int) or not isinstance(data, dict):
                raise ValueError("not a cockpit library")
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Set aside, not overwritten: the next write would be the end of it.
            aside = f"{self._path}.broken-{int(time.time())}"
            try:
                os.replace(self._path, aside)
            except OSError:
                pass
            Printr().print(
                f"The cockpit library could not be read ({error}); it is kept as {aside}.",
                color=LogType.ERROR,
                server_only=True,
            )
            return
        self._revision, self._data = revision, data
