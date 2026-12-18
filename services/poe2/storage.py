"""PoE2 settings, saved searches, bookmarks, the search history, purchases,
the characters with their builds and passive trees, as JSON in Wingman's
app data (APPDATA/WingmanAI/poe2/, not versioned, so updates keep them).

The settings live here rather than in Wingman's settings.yaml: they belong to
this one feature, and a file of its own needs no config migration.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Optional

from pydantic import TypeAdapter

from api.interface import (
    Poe2BuildProfile,
    Poe2HistoryEntry,
    Poe2ItemView,
    Poe2Purchase,
    Poe2SavedSearch,
    Poe2Settings,
)
from services.printr import Printr

MAX_BOOKMARKS = 500
MAX_SAVED = 200
MAX_HISTORY = 50
MAX_PURCHASES = 500

printr = Printr()

_saved_list = TypeAdapter(list[Poe2SavedSearch])
_bookmark_list = TypeAdapter(list[Poe2ItemView])
_history_list = TypeAdapter(list[Poe2HistoryEntry])
_purchase_list = TypeAdapter(list[Poe2Purchase])


class Storage:
    def __init__(self, folder: str):
        self.folder = folder
        self._lock = threading.Lock()
        os.makedirs(folder, exist_ok=True)

    def _path(self, name: str) -> str:
        return os.path.join(self.folder, name)

    def _read(self, name: str) -> Optional[bytes]:
        try:
            with open(self._path(name), "rb") as f:
                return f.read()
        except OSError:
            return None

    def _write(self, name: str, data: bytes) -> None:
        path = self._path(name)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)

    def _load(self, name: str, parse):
        raw = self._read(name)
        if raw is None:
            return None
        try:
            return parse(raw)
        except Exception as error:
            printr.print(f"[PoE2] {name} is unreadable, starting fresh: {error}", server_only=True)
            return None

    # --- settings -----------------------------------------------------------------

    def settings(self) -> Poe2Settings:
        with self._lock:
            return self._load("settings.json", Poe2Settings.model_validate_json) or Poe2Settings()

    def save_settings(self, settings: Poe2Settings) -> None:
        with self._lock:
            self._write("settings.json", settings.model_dump_json(indent=2).encode())

    # --- saved searches -----------------------------------------------------------

    def saved(self) -> list[Poe2SavedSearch]:
        with self._lock:
            return self._load("saved-searches.json", _saved_list.validate_json) or []

    def save_saved(self, searches: list[Poe2SavedSearch]) -> None:
        stored = [s.model_copy(update={"live_state": None}) for s in searches[:MAX_SAVED]]
        with self._lock:
            self._write("saved-searches.json", _saved_list.dump_json(stored, indent=2))

    # --- bookmarks ----------------------------------------------------------------

    def bookmarks(self) -> list[Poe2ItemView]:
        with self._lock:
            return self._load("bookmarks.json", _bookmark_list.validate_json) or []

    def save_bookmarks(self, items: list[Poe2ItemView]) -> None:
        with self._lock:
            self._write("bookmarks.json", _bookmark_list.dump_json(items[:MAX_BOOKMARKS], indent=2))

    # --- search history and purchases --------------------------------------------

    def history(self) -> list[Poe2HistoryEntry]:
        with self._lock:
            return self._load("history.json", _history_list.validate_json) or []

    def save_history(self, entries: list[Poe2HistoryEntry]) -> None:
        with self._lock:
            self._write("history.json", _history_list.dump_json(entries[:MAX_HISTORY], indent=2))

    def purchases(self) -> list[Poe2Purchase]:
        with self._lock:
            return self._load("purchases.json", _purchase_list.validate_json) or []

    def save_purchases(self, purchases: list[Poe2Purchase]) -> None:
        with self._lock:
            self._write("purchases.json", _purchase_list.dump_json(purchases[:MAX_PURCHASES], indent=2))

    # --- characters -----------------------------------------------------------------

    def characters(self) -> Optional[dict]:
        """The characters with their builds and trees (services/poe2/characters.py);
        None before the first save."""
        with self._lock:
            return self._load("characters.json", json.loads)

    def save_characters(self, content: dict) -> None:
        with self._lock:
            self._write("characters.json", json.dumps(content, indent=1).encode())

    def build_source_of(self, build_id: str) -> Optional[dict]:
        """What a build was imported from (a Maxroll planner, a Path of
        Building code), kept to switch stages without fetching again."""
        with self._lock:
            return self._load(os.path.join("build-sources", f"{_safe(build_id)}.json"), json.loads)

    def save_build_source_of(self, build_id: str, source: Optional[dict]) -> None:
        name = os.path.join("build-sources", f"{_safe(build_id)}.json")
        with self._lock:
            if source is None:
                try:
                    os.remove(self._path(name))
                except OSError:
                    pass
                return
            os.makedirs(self._path("build-sources"), exist_ok=True)
            self._write(name, json.dumps(source).encode())

    # --- before characters: read once to migrate ------------------------------------

    def build(self) -> Optional[Poe2BuildProfile]:
        with self._lock:
            return self._load("build.json", Poe2BuildProfile.model_validate_json)

    def save_build(self, build: Optional[Poe2BuildProfile]) -> None:
        with self._lock:
            if build is None:
                try:
                    os.remove(self._path("build.json"))
                except OSError:
                    pass
                return
            self._write("build.json", build.model_dump_json(indent=2).encode())

    def build_source(self) -> Optional[dict]:
        """What a build was imported from (a Maxroll planner, a Path of
        Building code), kept to switch stages without fetching again."""
        with self._lock:
            return self._load("build-source.json", json.loads)

    def save_build_source(self, source: Optional[dict]) -> None:
        with self._lock:
            if source is None:
                try:
                    os.remove(self._path("build-source.json"))
                except OSError:
                    pass
                return
            self._write("build-source.json", json.dumps(source).encode())

    # --- passive tree coach ------------------------------------------------------

    def tree(self) -> Optional[dict]:
        """The player's current tree (services/poe2/tree_coach.py)."""
        with self._lock:
            return self._load("tree.json", json.loads)

    def save_tree(self, state: dict) -> None:
        with self._lock:
            self._write("tree.json", json.dumps(state).encode())

    # --- key bindings import ------------------------------------------------------

    def keybindings_import(self) -> Optional[dict]:
        """{"at": Unix seconds, "mode": input mode, "count": commands changed}
        of the last key bindings import, None before the first."""
        with self._lock:
            return self._load("keybindings-import.json", json.loads)

    def save_keybindings_import(self, at: float, mode: Optional[str], count: int) -> None:
        with self._lock:
            self._write("keybindings-import.json", json.dumps({"at": at, "mode": mode, "count": count}).encode())

    @property
    def trade_data_dir(self) -> str:
        return self._path("trade-data")


def _safe(name: str) -> str:
    return "".join(ch for ch in name if ch.isalnum() or ch in "-_") or "build"
