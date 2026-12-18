"""The player's characters and their builds (docs/poe2.md, Characters and
builds): one JSON in PoE2's app data (`characters.json`), the build sources
kept to switch stages in `build-sources/<build id>.json`.

Each character has its builds (one active), its passive tree (what the
coach knows: imported, confirmed, quest points, undo) and a league. One
character is active: searches, the build, the coach and the vendor regex
follow it. Client.txt adds characters and switches between them
(services/poe2/client_log.py, OwnCharacters).

Any thread: the state sits behind a threading.Lock never held across an
await or a callback.
"""

from __future__ import annotations

import re

import difflib
import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from api.enums import Poe2BuildSource, Poe2CharacterSource
from api.interface import (
    Poe2ActiveCharacter,
    Poe2Build,
    Poe2BuildProfile,
    Poe2Character,
    Poe2Characters,
    Poe2CharacterTree,
)
from services.poe2 import build_guide

VERSION = 1
BACKUP_DIR = "pre-characters"
"""Where the single build and tree files of before go on migration."""
OLD_FILES = ("build.json", "build-source.json", "tree.json")


class CharacterNotFound(Exception):
    pass


class InvalidCharacter(ValueError):
    """A request Core can't take (a name used twice, no name). The message is fit for the user."""


def classes(name: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """(class, ascendancy) for a class or ascendancy name as the game logs
    it: "Master at Arms" -> ("Duelist", "Master at Arms"); unknown names
    stay the class."""
    if not name:
        return None, None
    from services.poe2 import passive_tree

    tree = passive_tree.bundled()
    ascendancy = tree.ascendancy_name(name)
    return tree.class_of(name) or name.strip(), ascendancy


def source_kind(profile: Poe2BuildProfile, url: Optional[str]) -> Poe2BuildSource:
    """The site a build came from: Icy Veins by its link, else the parser's."""
    if url and "icy-veins.com" in url.lower():
        return Poe2BuildSource.ICYVEINS
    return profile.source


_SITE_SUFFIX = re.compile(r"\s*[|\-–—]\s*(Mobalytics|Maxroll(\.gg)?|Icy Veins|poe2db|Path of Building)\s*$", re.IGNORECASE)


def clean_title(title: str) -> str:
    """A page title without the site's name: "Swordieswordster - Drelvak's … | Mobalytics"
    becomes "Swordieswordster - Drelvak's …"; the site is shown on its own."""
    return _SITE_SUFFIX.sub("", title or "").strip()


def new_build(profile: Poe2BuildProfile, url: Optional[str]) -> Poe2Build:
    return Poe2Build(
        title=clean_title(profile.title or "") or url or "Build",
        source_kind=source_kind(profile, url),
        source_url=url or None,
        stage=profile.stage,
        stages=list(profile.stages),
        profile=profile,
    )


def _tree_api(state: dict) -> Poe2CharacterTree:
    return Poe2CharacterTree(
        allocated=list(state.get("allocated") or []),
        confirmed=list(state.get("confirmed") or []),
        imported_from=state.get("source"),
        imported_at=state.get("imported_at"),
        quest_points=int(state.get("quest_points") or 0),
    )


@dataclass(frozen=True)
class CoachCharacter:
    """What the passive tree coach needs of the active character."""

    name: str
    level: Optional[int]
    level_source: Optional[str]
    """"client_log" or "import"."""
    class_name: Optional[str]
    ascendancy: Optional[str]


class Characters:
    def __init__(self, storage, on_change: Callable[[], None] = lambda: None):
        self.storage = storage
        self._on_change = on_change
        self._lock = threading.Lock()
        self._chars: list[dict] = []
        """Character fields as in Poe2Character, `builds` as Poe2Build,
        `tree` the coach's raw state, `level_source` "client_log"/"import"."""
        self._active: Optional[str] = None
        self._deleted: list[str] = []
        """Names the user deleted: the first read of Client.txt doesn't add them again."""
        self._profiles: dict[str, build_guide.BuildProfile] = {}
        raw = storage.characters()
        self.stored = raw is not None
        if raw:
            self._load(raw)

    # --- persistence ------------------------------------------------------------

    def _load(self, raw: dict) -> None:
        for c in raw.get("characters") or []:
            try:
                builds = [Poe2Build.model_validate(b) for b in c.get("builds") or []]
                builds = [b.model_copy(update={"title": clean_title(b.title) or b.title}) for b in builds]
            except Exception:  # one broken build must not lose the character
                builds = []
            record = {k: v for k, v in c.items() if k != "builds"}
            record["builds"] = builds
            record.setdefault("tree", {})
            self._chars.append(record)
        self._active = raw.get("active_character_id")
        if self._active and not any(c["id"] == self._active for c in self._chars):
            self._active = None
        self._deleted = list(raw.get("deleted_names") or [])

    def _dump(self) -> dict:
        return {
            "version": VERSION,
            "active_character_id": self._active,
            "deleted_names": list(self._deleted),
            "characters": [
                {**{k: v for k, v in c.items() if k != "builds"}, "builds": [b.model_dump(mode="json") for b in c["builds"]]}
                for c in self._chars
            ],
        }

    def _commit(self) -> None:
        """Saves (lock held by the caller); the change callback runs after."""
        self.storage.save_characters(self._dump())
        self.stored = True

    def _changed(self) -> None:
        try:
            self._on_change()
        except Exception:  # telling the client must not undo the change
            pass

    # --- reading ----------------------------------------------------------------

    def _api(self, c: dict) -> Poe2Character:
        return Poe2Character(
            id=c["id"],
            name=c["name"],
            class_name=c.get("class_name"),
            ascendancy=c.get("ascendancy"),
            level=c.get("level"),
            league=c.get("league"),
            source=Poe2CharacterSource(c.get("source") or "manual"),
            archived=bool(c.get("archived")),
            active_build_id=c.get("active_build_id"),
            builds=[b.model_copy() for b in c["builds"]],
            tree=_tree_api(c.get("tree") or {}),
        )

    def _find(self, character_id: str) -> dict:
        for c in self._chars:
            if c["id"] == character_id:
                return c
        raise CharacterNotFound("No character with that id.")

    def _by_name(self, name: str) -> Optional[dict]:
        key = name.strip().casefold()
        return next((c for c in self._chars if c["name"].casefold() == key), None)

    def all(self) -> Poe2Characters:
        with self._lock:
            return Poe2Characters(characters=[self._api(c) for c in self._chars], active_character_id=self._active)

    def get(self, character_id: str) -> Poe2Character:
        with self._lock:
            return self._api(self._find(character_id))

    @property
    def active_id(self) -> Optional[str]:
        with self._lock:
            return self._active

    def active(self) -> Optional[Poe2Character]:
        with self._lock:
            return self._api(self._find(self._active)) if self._active else None

    def by_name(self, name: str) -> Optional[Poe2Character]:
        with self._lock:
            c = self._by_name(name)
            return self._api(c) if c else None

    def is_known(self, name: str) -> bool:
        with self._lock:
            return self._by_name(name) is not None

    def counts(self) -> tuple[int, int]:
        """(characters not archived, builds of all characters)."""
        with self._lock:
            return sum(1 for c in self._chars if not c.get("archived")), sum(len(c["builds"]) for c in self._chars)

    def coach_character(self) -> Optional[CoachCharacter]:
        with self._lock:
            if not self._active:
                return None
            c = self._find(self._active)
            return CoachCharacter(
                c["name"], c.get("level"), c.get("level_source"), c.get("class_name"), c.get("ascendancy")
            )

    def summary(self) -> Optional[Poe2ActiveCharacter]:
        with self._lock:
            if not self._active:
                return None
            c = self._find(self._active)
            build = next((b for b in c["builds"] if b.id == c.get("active_build_id")), None)
            stage = None
            if build is not None and build.stage:
                stage = next((s.name for s in build.stages if s.id == build.stage), build.stage)
            return Poe2ActiveCharacter(
                id=c["id"], name=c["name"], class_name=c.get("class_name"), ascendancy=c.get("ascendancy"),
                level=c.get("level"), league=c.get("league"),
                build_title=clean_title(build.title) if build else None, stage=stage,
            )  # fmt: skip

    # --- characters -------------------------------------------------------------

    def _new(self, name: str, class_name: Optional[str], league: Optional[str], source: Poe2CharacterSource) -> dict:
        cls, asc = classes(class_name)
        record = {
            "id": uuid.uuid4().hex,
            "name": name.strip(),
            "class_name": cls,
            "ascendancy": asc,
            "level": None,
            "league": league,
            "source": source.value,
            "archived": False,
            "active_build_id": None,
            "builds": [],
            "tree": {},
        }
        self._chars.append(record)
        key = record["name"].casefold()
        self._deleted = [n for n in self._deleted if n.casefold() != key]
        return record

    def create(
        self,
        name: str,
        class_name: Optional[str] = None,
        league: Optional[str] = None,
        source: Poe2CharacterSource = Poe2CharacterSource.MANUAL,
        activate: bool = False,
    ) -> Poe2Character:
        """A new character; a name that exists already gives that one
        (class and league filled in where it has none)."""
        name = (name or "").strip()
        if not name:
            raise InvalidCharacter("A character needs a name.")
        with self._lock:
            record = self._by_name(name)
            if record is None:
                record = self._new(name, class_name, league, source)
            else:
                if class_name and not record.get("class_name"):
                    record["class_name"], record["ascendancy"] = classes(class_name)
                if league and not record.get("league"):
                    record["league"] = league
            if activate or self._active is None:
                self._active = record["id"]
            self._commit()
            out = self._api(record)
        self._changed()
        return out

    def update(
        self,
        character_id: str,
        name: Optional[str] = None,
        class_name: Optional[str] = None,
        league: Optional[str] = None,
        archived: Optional[bool] = None,
    ) -> Poe2Character:
        with self._lock:
            record = self._find(character_id)
            if name is not None and name.strip():
                other = self._by_name(name)
                if other is not None and other is not record:
                    raise InvalidCharacter(f"There is a character named {other['name']} already.")
                record["name"] = name.strip()
            if class_name is not None:
                record["class_name"], record["ascendancy"] = classes(class_name) if class_name.strip() else (None, None)
            if league is not None:
                record["league"] = league.strip() or None
            if archived is not None:
                record["archived"] = bool(archived)
            self._commit()
            out = self._api(record)
        self._changed()
        return out

    def delete(self, character_id: str) -> None:
        with self._lock:
            record = self._find(character_id)
            self._chars.remove(record)
            self._deleted = (self._deleted + [record["name"]])[-100:]
            for build in record["builds"]:
                self._profiles.pop(build.id, None)
                self.storage.save_build_source_of(build.id, None)
            if self._active == character_id:
                rest = [c for c in self._chars if not c.get("archived")] or self._chars
                self._active = rest[0]["id"] if rest else None
            self._commit()
        self._changed()

    def activate(self, character_id: str) -> Poe2Character:
        """Makes it the active character. Returns it; no change event when
        it was active already."""
        with self._lock:
            record = self._find(character_id)
            same = self._active == character_id
            self._active = character_id
            if not same:
                self._commit()
            out = self._api(record)
        if not same:
            self._changed()
        return out

    def _ensure_active(self, league: Optional[str]) -> tuple[dict, bool]:
        """(the active character, made now); lock held by the caller."""
        if self._active:
            return self._find(self._active), False
        n = len(self._chars) + 1
        while self._by_name(f"Character {n}") is not None:
            n += 1
        record = self._new(f"Character {n}", None, league, Poe2CharacterSource.MANUAL)
        self._active = record["id"]
        return record, True

    def ensure_active(self, league: Optional[str] = None) -> Poe2Character:
        """The active character; without one a new "Character n"."""
        with self._lock:
            record, made = self._ensure_active(league)
            if made:
                self._commit()
            out = self._api(record)
        if made:
            self._changed()
        return out

    def fill_leagues(self, league: str) -> None:
        """Characters added before the trade data (and its default league) was there."""
        with self._lock:
            missing = [c for c in self._chars if not c.get("league")]
            for c in missing:
                c["league"] = league
            if missing:
                self._commit()
        if missing:
            self._changed()

    # --- from the game log and imports -----------------------------------------

    def _seen(self, record: Optional[dict], name: str, character_class: str, level: int, league, source) -> dict:
        if record is None:
            record = self._new(name, character_class or None, league, source)
        elif character_class:
            cls, asc = classes(character_class)
            record["class_name"] = cls
            if asc:
                record["ascendancy"] = asc
        if level:
            record["level"] = level
            record["level_source"] = "client_log"
        return record

    def seen(
        self, name: str, character_class: str, level: int, league: Optional[str], activate: bool
    ) -> tuple[Poe2Character, bool, bool]:
        """Client.txt showed the player's character: added when unknown
        (source log), class and level updated, activated with `activate`.
        Returns (character, added, switched)."""
        with self._lock:
            record = self._by_name(name)
            added = record is None
            record = self._seen(record, name, character_class, level, league, Poe2CharacterSource.LOG)
            switched = activate and self._active != record["id"]
            if switched or self._active is None:
                self._active = record["id"]
            self._commit()
            out = self._api(record)
        self._changed()
        return out, added, switched

    def merge_scan(self, found: dict, current: Optional[str], league: Optional[str]) -> None:
        """The log's first read: `found` name -> LogEvent of its last level-up
        (the latest last). Names the user deleted stay deleted; without an
        active character the one playing last becomes active."""
        with self._lock:
            deleted = {n.casefold() for n in self._deleted}
            for name, event in found.items():
                record = self._by_name(name)
                if record is None and name.casefold() in deleted:
                    continue
                self._seen(record, name, event.character_class, event.level, league, Poe2CharacterSource.LOG)
            if self._active is None:
                pick = self._by_name(current) if current else None
                if pick is None:
                    pick = next((self._by_name(n) for n in reversed(list(found)) if self._by_name(n)), None)
                if pick is not None:
                    self._active = pick["id"]
            if found or self._active:
                self._commit()
        self._changed()

    def imported(self, fields: dict, league: Optional[str]) -> Poe2Character:
        """A character import (POST /poe2/tree/current) with the character's
        name merges into the character of that name or adds one (source
        import); without a name it is the active character's. The character
        becomes the active one; its class, ascendancy and level come from the
        import where the log gave none."""
        name = (fields.get("character_name") or "").strip()
        with self._lock:
            record = self._by_name(name) if name else None
            if record is None and name:
                record = self._new(name, fields.get("ascendancy") or fields.get("class_name"), league, Poe2CharacterSource.IMPORT)
            if record is None:
                record, _ = self._ensure_active(league)
            if not record.get("class_name") and (fields.get("class_name") or fields.get("ascendancy")):
                record["class_name"], record["ascendancy"] = classes(fields.get("ascendancy") or fields.get("class_name"))
            if fields.get("ascendancy") and not record.get("ascendancy"):
                record["ascendancy"] = classes(fields["ascendancy"])[1] or fields["ascendancy"]
            level = fields.get("level")
            if level and (record.get("level_source") != "client_log" or not record.get("level")):
                record["level"], record["level_source"] = level, "import"
            self._active = record["id"]
            self._commit()
            out = self._api(record)
        self._changed()
        return out

    # --- the passive tree -------------------------------------------------------

    def tree_state(self) -> dict:
        """The active character's tree for the coach ({} without one)."""
        with self._lock:
            if not self._active:
                return {}
            return dict(self._find(self._active).get("tree") or {})

    def save_tree_state(self, state: dict) -> None:
        """The active character's tree (a new "Character n" without one)."""
        with self._lock:
            record, _ = self._ensure_active(None)
            record["tree"] = state
            self._commit()
        self._changed()

    # --- builds -----------------------------------------------------------------

    def _build_of(self, record: dict, build_id: str) -> Poe2Build:
        for b in record["builds"]:
            if b.id == build_id:
                return b
        raise CharacterNotFound("No build with that id.")

    def add_build(
        self, character_id: str, build: Poe2Build, profile: build_guide.BuildProfile, source: Optional[dict]
    ) -> Poe2Build:
        """Adds the build and makes it the character's active one; a build
        from the same link replaces the one there (same id)."""
        with self._lock:
            record = self._find(character_id)
            same = next((b for b in record["builds"] if build.source_url and b.source_url == build.source_url), None)
            if same is not None:
                build = build.model_copy(update={"id": same.id, "added_at": same.added_at})
                record["builds"][record["builds"].index(same)] = build
            else:
                record["builds"].append(build)
            record["active_build_id"] = build.id
            self._profiles[build.id] = profile
            self.storage.save_build_source_of(build.id, source)
            self._commit()
        self._changed()
        return build

    def replace_build(self, character_id: str, build_id: str, profile: build_guide.BuildProfile) -> Poe2Build:
        """The same build with a new profile (another stage, a must-have mod)."""
        with self._lock:
            record = self._find(character_id)
            old = self._build_of(record, build_id)
            api = profile.to_api()
            build = old.model_copy(update={"profile": api, "stage": api.stage, "stages": list(api.stages)})
            record["builds"][record["builds"].index(old)] = build
            self._profiles[build_id] = profile
            self._commit()
        self._changed()
        return build

    def remove_build(self, character_id: str, build_id: str) -> None:
        with self._lock:
            record = self._find(character_id)
            build = self._build_of(record, build_id)
            record["builds"].remove(build)
            if record.get("active_build_id") == build_id:
                record["active_build_id"] = record["builds"][-1].id if record["builds"] else None
            self._profiles.pop(build_id, None)
            self.storage.save_build_source_of(build_id, None)
            self._commit()
        self._changed()

    def activate_build(self, character_id: str, build_id: str) -> Poe2Build:
        with self._lock:
            record = self._find(character_id)
            build = self._build_of(record, build_id)
            changed = record.get("active_build_id") != build_id
            record["active_build_id"] = build_id
            if changed:
                self._commit()
        if changed:
            self._changed()
        return build

    def build(self, character_id: str, build_id: str) -> Poe2Build:
        with self._lock:
            return self._build_of(self._find(character_id), build_id)

    def profile(self, build_id: str) -> Optional[build_guide.BuildProfile]:
        """The build's profile for the searches and the coach (cached)."""
        with self._lock:
            cached = self._profiles.get(build_id)
            if cached is not None:
                return cached
            build = next((b for c in self._chars for b in c["builds"] if b.id == build_id), None)
            if build is None:
                return None
            profile = build_guide.BuildProfile.from_api(build.profile)
            self._profiles[build_id] = profile
            return profile

    def active_pair(self) -> tuple[Optional[str], Optional[str]]:
        """(active character id, its active build id)."""
        with self._lock:
            if not self._active:
                return None, None
            return self._active, self._find(self._active).get("active_build_id")

    def active_build(self) -> Optional[build_guide.BuildProfile]:
        _, build_id = self.active_pair()
        return self.profile(build_id) if build_id else None

    def build_source(self, build_id: str) -> Optional[dict]:
        return self.storage.build_source_of(build_id)


# --- migration ---------------------------------------------------------------------


def migrate(storage, league: Optional[str], scan: Callable[[], Optional[object]]) -> Optional[dict]:
    """The single build and the global tree of before become one character
    (on first load, when there is no characters.json yet): named after the
    imported character, else after the latest character in Client.txt
    whose class matches (`scan()` reads it, None when it may not), else
    "Character 1". The old files move to `pre-characters/` as a backup.
    Returns the new store's content, or None when there was nothing to migrate."""
    old_build = storage.build()
    old_source = storage.build_source()
    old_tree = storage.tree() or {}
    if old_build is None and not old_tree:
        return None
    name = (old_tree.get("character_name") or "").strip()
    source = Poe2CharacterSource.IMPORT if name else Poe2CharacterSource.MANUAL
    want = old_tree.get("ascendancy") or old_tree.get("class_name")
    if old_build is not None:
        want = old_build.ascendancy or old_build.class_name or want
    level, level_source = old_tree.get("level"), "import" if old_tree.get("level") else None
    log_class = None
    if not name:
        result = scan()
        want_class = classes(want)[0] if want else None
        for event in reversed(list(getattr(result, "characters", {}).values())):
            if want_class is None or classes(event.character_class)[0] == want_class:
                name, log_class = event.name, event.character_class
                level, level_source = event.level, "client_log"
                source = Poe2CharacterSource.LOG
                break
    cls, asc = classes(log_class or want)
    if old_tree.get("ascendancy"):
        asc = asc or classes(old_tree["ascendancy"])[1]
    record = {
        "id": uuid.uuid4().hex,
        "name": name or "Character 1",
        "class_name": cls,
        "ascendancy": asc,
        "level": level,
        "level_source": level_source,
        "league": league,
        "source": source.value,
        "archived": False,
        "active_build_id": None,
        "builds": [],
        "tree": old_tree,
    }
    if old_build is not None:
        build = new_build(old_build, old_build.url or None)
        record["builds"] = [build.model_dump(mode="json")]
        record["active_build_id"] = build.id
        if old_source:
            storage.save_build_source_of(build.id, old_source)
    content = {"version": VERSION, "active_character_id": record["id"], "deleted_names": [], "characters": [record]}
    storage.save_characters(content)
    backup = os.path.join(storage.folder, BACKUP_DIR)
    os.makedirs(backup, exist_ok=True)
    for file in OLD_FILES:
        path = os.path.join(storage.folder, file)
        if os.path.exists(path):
            shutil.move(path, os.path.join(backup, file))
    return content


# --- "switch to my Mercenary" ---------------------------------------------------------


@dataclass
class Choice:
    """What a spoken switch asks for: a character, a build, a stage, or a
    question when it is ambiguous, or `error` when nothing matches."""

    character_id: Optional[str] = None
    build_id: Optional[str] = None
    stage: Optional[str] = None
    """A stage id of the build."""
    question: Optional[str] = None
    error: Optional[str] = None


_FILLER = ("my ", "the ", "to ", "build ", "character ")


def _clean(text: Optional[str]) -> str:
    text = (text or "").strip().casefold().strip(".!?\"'")
    changed = True
    while changed:
        changed = False
        for word in _FILLER:
            if text.startswith(word):
                text, changed = text[len(word) :].strip(), True
    for word in (" build", " character", " stage"):
        if text.endswith(word):
            text = text[: -len(word)].strip()
    return text


def describe(c: Poe2Character) -> str:
    """"Kessa (Mercenary 34)"."""
    who = " ".join(str(x) for x in (c.ascendancy or c.class_name, c.level) if x)
    return f"{c.name} ({who})" if who else c.name


def _pick_characters(chars: list[Poe2Character], q: str) -> list[Poe2Character]:
    exact = [c for c in chars if c.name.casefold() == q]
    if exact:
        return exact
    named = [c for c in chars if q in c.name.casefold() or (len(c.name) > 2 and c.name.casefold() in q)]
    if named:
        return named
    by_class = [
        c for c in chars
        if any(x and (x.casefold() == q or x.casefold() in q.split() or x.casefold() in q) for x in (c.class_name, c.ascendancy))
    ]  # fmt: skip
    if by_class:
        return by_class
    names = {c.name.casefold(): c for c in chars}
    close = difflib.get_close_matches(q, list(names), n=3, cutoff=0.75)
    return [names[n] for n in close]


def _pick_builds(builds: list[Poe2Build], q: str) -> list[tuple[Poe2Build, Optional[str]]]:
    """(build, stage id or None) pairs the words fit: a stage name first,
    then the title, then the site."""
    stages = [(b, s.id) for b in builds for s in b.stages if s.name.casefold() == q or s.id.casefold() == q]
    if not stages:
        stages = [(b, s.id) for b in builds for s in b.stages if q and q in s.name.casefold()]
    if stages:
        return stages
    titled = [(b, None) for b in builds if q and (q in b.title.casefold() or b.title.casefold() in q)]
    if titled:
        return titled
    return [(b, None) for b in builds if b.source_kind.value == q]


def choose(characters: Poe2Characters, character: Optional[str], build: Optional[str]) -> Choice:
    """Matches spoken words to a character (name, class or ascendancy) and a
    build (stage name, title or site) of it. Archived characters only count
    when no other fits. Ambiguous: a short question."""
    chars = characters.characters
    active = next((c for c in chars if c.id == characters.active_character_id), None)
    target = active
    if character and _clean(character):
        q = _clean(character)
        found = _pick_characters(chars, q)
        if len(found) > 1 and any(not c.archived for c in found):
            found = [c for c in found if not c.archived]
        if not found:
            known = ", ".join(describe(c) for c in chars if not c.archived) or "none yet"
            return Choice(error=f'No character matches "{character}". Characters: {known}.')
        if len(found) > 1:
            return Choice(question="Which one: " + ", ".join(describe(c) for c in found[:4]) + "?")
        target = found[0]
    if not (build and _clean(build)):
        if target is None:
            return Choice(error="No character yet: add one in Settings › Path of Exile 2.")
        return Choice(character_id=target.id)
    q = _clean(build)
    if target is not None:
        options = _pick_builds(target.builds, q)
        if len(options) > 1:
            mine = [o for o in options if o[0].id == target.active_build_id]
            options = mine if len(mine) == 1 else options
        if len(options) == 1:
            b, stage = options[0]
            return Choice(character_id=target.id, build_id=b.id, stage=stage)
        if len(options) > 1:
            names = [f"{b.title} ({next((s.name for s in b.stages if s.id == st), st)})" if st else b.title for b, st in options[:4]]
            return Choice(question="Which build: " + ", ".join(names) + "?")
    if character:
        name = target.name if target else character
        return Choice(error=f'{name} has no build matching "{build}".')
    # Not the active character's: another character's build switches both.
    everywhere = [(c, b, s) for c in chars for b, s in _pick_builds(c.builds, q)]
    if len(everywhere) == 1:
        c, b, s = everywhere[0]
        return Choice(character_id=c.id, build_id=b.id, stage=s)
    if len(everywhere) > 1:
        return Choice(question="Which build: " + ", ".join(f"{b.title} of {c.name}" for c, b, _ in everywhere[:4]) + "?")
    return Choice(error=f'No build matches "{build}".')
