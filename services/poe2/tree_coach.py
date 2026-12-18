"""The passive tree coach: "where does my next point go?" (docs/poe2.md,
Passive tree coach).

Three inputs:
- the guide's tree from the loaded build (`BuildProfile.passives`): its order
  is Mobalytics' priority list or Maxroll's allocation history; the guide's
  other nodes (Mobalytics' rest, Path of Building's set) come nearest first;
- the player's current tree: an imported character (Mobalytics character
  page JSON, or a Maxroll planner / Path of Building code of the character)
  plus the points the player confirms or takes back;
- the character level for the points there are (level - 1 plus the quest
  points the player set; nothing else): Client.txt's level-up of the same
  character (the active character's name; without characters the imported
  one's name, else the guide's class), else the imported character's level,
  else the active character's.

The class and ascendancy come from the guide first, then the imported
character; Client.txt only fills gaps.

The answer is the guide's next nodes the player lacks, each with the cheapest
way there from a node the player has and a landmark to find it by. Paths
prefer the guide's own nodes. Everything runs on the bundled tree export
(passive_tree.py); only an import from a link fetches anything.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Iterable, Optional

from api.enums import Poe2BuildSource, Poe2TreeNodeKind
from api.interface import (
    Poe2BuildPassives,
    Poe2TreeEdge,
    Poe2TreeLandmark,
    Poe2TreeNext,
    Poe2TreeNode,
    Poe2TreePoints,
    Poe2TreeState,
    Poe2TreeTarget,
    Poe2TreeView,
    Poe2TreeViewNode,
)
from services.poe2 import build_import, build_sources, game_data
from services.poe2.passive_tree import CREDIT, LANDMARK_KINDS, PassiveTree, TreeNode

MAX_UNDO = 50
MAX_COUNT = 10
DEFAULT_RADIUS = 1500
MAX_RADIUS = 6000
VIEW_TARGETS = 3
PATH_NAMES = 4
"""Steps named in a description before "…"."""
CHARACTER_PAGE = "/characters/"
"""In a Mobalytics character page's URL; build pages have a real priority order."""


class NoGuide(Exception):
    """No build, or a build without a passive tree. The message is fit for the user."""


class UnknownNodes(Exception):
    """None of the given node ids is on the tree."""


# --- the guide ---------------------------------------------------------------------


class Guide:
    """The guide's tree split for the coach: main tree nodes in order, the
    rest nearest first, ascendancy nodes in order."""

    def __init__(
        self, passives: Poe2BuildPassives, source: Poe2BuildSource, tree: PassiveTree, url: str = ""
    ):
        listed = [p.id for p in passives.priority]
        if source == Poe2BuildSource.MOBALYTICS and CHARACTER_PAGE in (url or ""):
            # A character page's priority list is grouped, not ordered.
            source = Poe2BuildSource.POB
        if source == Poe2BuildSource.MAXROLL:
            ordered_all = listed or list(passives.allocated)
            rest_all: list[int] = []
        elif source == Poe2BuildSource.MOBALYTICS:
            ordered_all = listed
            rest_all = [n for n in passives.allocated if n not in set(listed)]
        else:  # Path of Building and text: a set, no order.
            ordered_all = []
            rest_all = list(dict.fromkeys(list(passives.allocated) + listed))
        self.ordered, asc_ordered = tree.split(ordered_all)
        self.rest, asc_rest = tree.split(rest_all)
        main_extra, asc_extra = tree.split(p.id for p in passives.ascendancy)
        self.ascendancy = list(dict.fromkeys(asc_extra + asc_ordered + asc_rest))
        self.rest = [n for n in dict.fromkeys(self.rest + main_extra) if n not in set(self.ordered)]
        starts = {n.id for n in tree.nodes.values() if n.kind == "start"}
        self.ordered = [n for n in dict.fromkeys(self.ordered) if n not in starts]
        self.rest = [n for n in self.rest if n not in starts]
        self.names = {p.id: p.name for p in list(passives.priority) + list(passives.ascendancy) if p.name}

    @property
    def main(self) -> set[int]:
        return set(self.ordered) | set(self.rest)


# --- the player's tree -------------------------------------------------------------


def current_from_mobalytics(build: dict) -> dict:
    """The allocated nodes of a Mobalytics character page (`character.build`
    with `meta`), as state fields."""
    if not isinstance(build, dict) or not isinstance(build.get("passiveTree"), dict):
        raise build_sources.NotABuild("This is not a Mobalytics character: its passive tree is missing.")
    passives = build_sources._mobalytics_passives(build["passiveTree"])
    if passives is None:
        raise build_sources.NotABuild("This Mobalytics character has no passive tree.")
    meta = build.get("meta") or {}
    return {
        "source": Poe2BuildSource.MOBALYTICS.value,
        "class_name": meta.get("class") or None,
        "ascendancy": meta.get("ascendancy") or None,
        "level": build_sources._int(meta.get("level")),
        "character_name": str(meta.get("name") or "") or None,
        "allocated": _all_nodes(passives),
    }


def _all_nodes(passives: Poe2BuildPassives) -> list[int]:
    """Main tree and ascendancy; weapon set nodes are left out (their points
    are a pool of their own)."""
    return list(dict.fromkeys(list(passives.allocated) + [p.id for p in passives.ascendancy]))


async def current_from_source(source: str, transport=None) -> dict:
    """A Maxroll planner or a Path of Building code (or link) of the
    character: only its tree is read."""
    found = build_import.classify(source)
    if found.kind in ("maxroll", "maxroll_guide"):
        planner = await build_import.maxroll_planner(found, transport)
        inner = build_sources.maxroll_inner(planner)
        profiles = [p for p in inner["profiles"] if isinstance(p, dict)]
        index = build_sources._int(inner.get("activeProfile")) or 0
        profile = profiles[index] if 0 <= index < len(profiles) else profiles[0]
        passives = build_sources._maxroll_passives(profile.get("passives") or {})
        ascendancy, class_name = game_data.bundled().ascendancy(profile.get("ascendancy"))
        return {
            "source": Poe2BuildSource.MAXROLL.value,
            "class_name": class_name or game_data.bundled().class_name(profile.get("class")),
            "ascendancy": ascendancy,
            "level": build_sources._int(profile.get("level")),
            "allocated": _all_nodes(passives) if passives else [],
            "title": str(planner.get("name") or "") or None,
            "url": found.url or None,
        }
    root = build_sources.decode_pob(await build_import.pob_code(found, transport))
    build = root.find("Build")
    tree = root.find("Tree")
    specs = tree.findall("Spec") if tree is not None else []
    nodes: list[int] = []
    if specs:
        index = (build_sources._int(tree.get("activeSpec")) or 1) - 1
        spec = specs[index] if 0 <= index < len(specs) else specs[0]
        nodes = [n for n in (build_sources._int(x) for x in (spec.get("nodes") or "").split(",")) if n is not None]
    ascendancy = build.get("ascendClassName") or None
    return {
        "source": Poe2BuildSource.POB.value,
        "class_name": build.get("className") or None,
        "ascendancy": None if ascendancy == "None" else ascendancy,
        "level": build_sources._int(build.get("level")),
        "allocated": nodes,
        "url": found.url or None,
    }


# --- the coach ----------------------------------------------------------------------


def _api_node(tree: PassiveTree, node: TreeNode, class_name, ascendancy) -> Poe2TreeNode:
    shown = tree.shown(node, class_name, ascendancy)
    return Poe2TreeNode(
        id=shown.id, name="Class start" if shown.kind == "start" else shown.name, kind=Poe2TreeNodeKind(shown.kind), stats=list(shown.stats),
        x=shown.x, y=shown.y, ascendancy=shown.ascendancy,
    )  # fmt: skip


def _label(node: Poe2TreeNode) -> str:
    if node.kind in (Poe2TreeNodeKind.NOTABLE, Poe2TreeNodeKind.KEYSTONE):
        return f"{node.name} ({node.kind.value})"
    if node.kind == Poe2TreeNodeKind.JEWEL:
        return "a jewel socket"
    return node.name or "a passive"


def describe(target: Poe2TreeTarget) -> str:
    """"Brutal (notable), 3 points up of Class start; on the way: Melee
    Damage, Stun", or "… 2 points on from Stun, up of Class start" when the
    way starts elsewhere than at the landmark."""
    n = len(target.path)
    text = f"{_label(target.node)}, {n} point{'s' if n != 1 else ''}"
    landmark, start = target.landmark, target.from_node
    direction = landmark.direction if landmark and landmark.direction != "here" else None
    if start and landmark and start.id != landmark.node.id:
        text += f" on from {start.name}" + (f", {direction} of {landmark.node.name}" if direction else "")
    elif direction:
        text += f" {direction} of {landmark.node.name}"
    elif start:
        text += f" from {start.name}"
    steps = [s.name or "a passive" for s in target.path[:-1]]
    if steps:
        named = steps[:PATH_NAMES] + (["…"] if len(steps) > PATH_NAMES else [])
        text += "; on the way: " + ", ".join(named)
    return text


class TreeCoach:
    """State behind a lock never held across an await; any thread."""

    def __init__(
        self,
        storage,
        build: Callable[[], Any],
        levels: Callable[[], list[tuple[str, str, int]]],
        send: Callable[[Poe2TreeState], None] = lambda state: None,
        tree: Callable[[], PassiveTree] = None,
        transport=None,
        character: Callable[[], Any] = lambda: None,
    ):
        """`build()` gives the loaded BuildProfile or None, `levels()` each
        character's last level-up in Client.txt as (name, class, level), the
        latest first, `send(state)` tells the client and skills that the
        current tree changed, `character()` the active character
        (characters.CoachCharacter) or None. `storage.tree()` and
        `storage.save_tree()` are the active character's tree."""
        from services.poe2 import passive_tree

        self.storage = storage
        self._build = build
        self._levels = levels
        self._send = send
        self._tree = tree or passive_tree.bundled
        self._transport = transport
        self._character = character
        self._lock = threading.Lock()
        self._state: dict = storage.tree() or {}
        self._suggested: list[int] = []

    @property
    def tree(self) -> PassiveTree:
        return self._tree()

    def reload(self) -> None:
        """Another character is active: its tree, nothing named to confirm."""
        state = self.storage.tree() or {}
        with self._lock:
            self._state, self._suggested = state, []

    # --- state ------------------------------------------------------------------

    def _save(self, state: dict) -> Poe2TreeState:
        with self._lock:
            self._state = state
        self.storage.save_tree(state)
        api = self.state()
        self._send(api)
        return api

    def _copy(self) -> dict:
        with self._lock:
            return {k: (list(v) if isinstance(v, list) else v) for k, v in self._state.items()}

    def _guide_class(self) -> Optional[str]:
        build = self._build()
        if build is None:
            return None
        return self.tree.class_of(build.ascendancy) or self.tree.class_of(build.class_name)

    def _log_entry(self, state: dict) -> Optional[tuple[str, str, int]]:
        """Client.txt's last level-up of the character the coach plans for:
        the imported character's name; an import without a name, its class
        at its level or above; without an import, the guide's class (or,
        without a guide, the latest). None when Client.txt has none of it."""
        tree = self.tree
        entries = [e for e in self._levels() or [] if e and e[0]]
        active = self._character()
        if active is not None:
            # The active character's own level-ups only.
            key = active.name.casefold()
            return next((e for e in entries if e[0].casefold() == key), None)
        name = state.get("character_name")
        if name:
            return next((e for e in entries if e[0].casefold() == str(name).casefold()), None)
        if state.get("source"):
            want = tree.class_of(state.get("ascendancy") or state.get("class_name"))
            least = int(state.get("level") or 0)
            return next((e for e in entries if want and tree.class_of(e[1]) == want and e[2] >= least), None)
        build = self._build()
        if build is None:
            return entries[0] if entries else None
        want = self._guide_class()
        return next((e for e in entries if want and tree.class_of(e[1]) == want), None)

    def _who(self, state: Optional[dict] = None) -> tuple[Optional[str], Optional[str]]:
        """(class, ascendancy): the guide's, else the imported character's,
        else Client.txt's for the same character (the game logs the
        ascendancy once there is one)."""
        tree = self.tree
        state = state if state is not None else self._copy()
        entry = self._log_entry(state)
        log_class = entry[1] if entry else None
        build = self._build()
        active = self._character()
        cls = (
            self._guide_class()
            or tree.class_of(state.get("ascendancy") or state.get("class_name"))
            or tree.class_of(active.ascendancy or active.class_name if active else None)
            or tree.class_of(log_class)
        )
        names = (
            build.ascendancy if build is not None else None, state.get("ascendancy"),
            active.ascendancy if active else None, log_class,
        )  # fmt: skip
        for name in names:
            found = tree.ascendancy_name(name)
            if found and tree.class_of(found) == cls:
                return cls, found
        # No name given: the ascendancy whose nodes the guide, else the character, has.
        guide_nodes: list[int] = []
        if build is not None and build.passives is not None:
            guide_nodes = [p.id for p in build.passives.ascendancy] + list(build.passives.allocated)
        for nodes in (guide_nodes, state.get("allocated") or []):
            for n in nodes:
                node = tree.nodes.get(n)
                if node is not None and node.ascendancy and tree.class_of(node.ascendancy) == cls:
                    return cls, node.ascendancy
        return cls, None

    def _points(self, state: dict) -> Poe2TreePoints:
        tree = self.tree
        entry = self._log_entry(state)
        character = None
        if entry is not None:
            character, _, level = entry
            source = "client_log"
        else:
            level, source = state.get("level"), "import"
            active = self._character()
            if not level and active is not None and active.level:
                level, source = active.level, active.level_source or "import"
        note = None
        if not level:
            level, source = None, None
            what = "level" if state.get("allocated") else "level or passive tree"
            note = (
                f"The coach doesn't know the player's {what} yet: Client.txt has no level-up of "
                "this character. Import the character (its Mobalytics character page) or confirm "
                "the points taken."
            )
            other = next(iter(self._levels() or []), None)
            if other:
                note += f" (Client.txt's last level-up is another character's: {other[0]}, level {other[2]} {other[1]}.)"
        quest = int(state.get("quest_points") or 0)
        main, _ = tree.split(state.get("allocated") or [])
        spent = sum(1 for n in main if tree.nodes[n].kind != "start")
        total = level - 1 + quest if level else None
        return Poe2TreePoints(
            level=level, level_source=source, quest_points=quest, total=total, spent=spent,
            available=max(0, total - spent) if total is not None else None,
            character_name=character, note=note,
        )  # fmt: skip

    def state(self) -> Poe2TreeState:
        state = self._copy()
        cls, asc = self._who(state)
        return Poe2TreeState(
            source=state.get("source"),
            url=state.get("url"),
            title=state.get("title"),
            imported_at=state.get("imported_at"),
            class_name=cls,
            ascendancy=asc,
            level=state.get("level"),
            character_name=state.get("character_name"),
            allocated=list(state.get("allocated") or []),
            confirmed=list(state.get("confirmed") or []),
            can_undo=bool(state.get("undo")),
            quest_points=int(state.get("quest_points") or 0),
            points=self._points(state),
        )

    def import_current(self, fields: dict, url: Optional[str] = None, title: Optional[str] = None) -> Poe2TreeState:
        """A new current tree; confirmed points and undo start over, quest
        points stay."""
        known = [n for n in fields.get("allocated") or [] if n in self.tree.nodes]
        if not known:
            raise build_sources.NotABuild("That character has no passive nodes Core knows.")
        old = self._copy()
        state = {
            "source": fields.get("source"),
            "url": url or fields.get("url"),
            "title": title or fields.get("title"),
            "imported_at": time.time(),
            "class_name": fields.get("class_name"),
            "ascendancy": fields.get("ascendancy"),
            "level": fields.get("level"),
            "character_name": fields.get("character_name"),
            "allocated": known,
            "confirmed": [],
            "undo": [],
            "quest_points": old.get("quest_points") or 0,
        }
        return self._save(state)

    async def import_from(self, url: Optional[str], title: Optional[str], data: Optional[dict]) -> Poe2TreeState:
        if data is not None:
            return self.import_current(current_from_mobalytics(data), url, title)
        if not url:
            raise build_sources.NotABuild("Send Mobalytics' character JSON or a link or code of the character.")
        fields = await current_from_source(url, self._transport)
        return self.import_current(fields, None, title)

    def clear(self) -> Poe2TreeState:
        """Forget the import and the confirmed points; quest points stay."""
        quest = self._copy().get("quest_points") or 0
        return self._save({"quest_points": quest})

    def allocate(self, node_ids: Iterable[int], allocated: bool = True, undoable: bool = True) -> Poe2TreeState:
        """The player took (or, with allocated False, gave back) these nodes.
        `undoable` False: the game itself said so (Client.txt), nothing for
        undo to take back."""
        ids = [n for n in dict.fromkeys(node_ids) if n in self.tree.nodes]
        if not ids:
            raise UnknownNodes("None of these nodes is on the passive tree.")
        state = self._copy()
        have = list(state.get("allocated") or [])
        confirmed = list(state.get("confirmed") or [])
        if allocated:
            changed = [n for n in ids if n not in have]
            have += changed
            confirmed += [n for n in changed if n not in confirmed]
            was_confirmed: list[int] = []
        else:
            changed = [n for n in ids if n in have]
            was_confirmed = [n for n in changed if n in confirmed]
            have = [n for n in have if n not in changed]
            confirmed = [n for n in confirmed if n not in changed]
        if not changed:
            return self.state()
        state["allocated"], state["confirmed"] = have, confirmed
        if undoable:
            state["undo"] = (list(state.get("undo") or []) + [
                {"ids": changed, "allocated": allocated, "confirmed": was_confirmed}
            ])[-MAX_UNDO:]  # fmt: skip
        return self._save(state)

    def logged(self, text_id: str, allocated: bool = True) -> Optional[Poe2TreeState]:
        """Client.txt showed the active character allocate (or refund) the
        node with this text id ("strength37"). None for an id the bundled
        tree doesn't know (a newer patch)."""
        node = self.tree.by_text_id(text_id)
        if node is None:
            return None
        with self._lock:
            self._suggested = [n for n in self._suggested if n != node.id]
        return self.allocate([node.id], allocated, undoable=False)

    def undo(self) -> Optional[Poe2TreeState]:
        """Takes the last allocate back. None when there is nothing to undo."""
        state = self._copy()
        stack = list(state.get("undo") or [])
        if not stack:
            return None
        last = stack.pop()
        have = list(state.get("allocated") or [])
        confirmed = list(state.get("confirmed") or [])
        if last["allocated"]:
            gone = set(last["ids"])
            have = [n for n in have if n not in gone]
            confirmed = [n for n in confirmed if n not in gone]
        else:
            have += [n for n in last["ids"] if n not in have]
            confirmed += [n for n in last.get("confirmed") or [] if n not in confirmed]
        state.update(allocated=have, confirmed=confirmed, undo=stack)
        return self._save(state)

    def set_quest_points(self, points: int) -> Poe2TreeState:
        state = self._copy()
        state["quest_points"] = max(0, int(points))
        return self._save(state)

    def confirm_suggested(self) -> Optional[list[int]]:
        """The points named in the last answer, as taken. None when there was none."""
        with self._lock:
            ids, self._suggested = self._suggested, []
        if not ids:
            return None
        self.allocate(ids)
        return ids

    # --- answers ----------------------------------------------------------------

    def _guide(self) -> tuple[Guide, Any]:
        build = self._build()
        if build is None:
            raise NoGuide("No build guide loaded. Load one in the PoE2 build page first.")
        passives = build.passives
        if passives is None or not (passives.allocated or passives.priority or passives.ascendancy):
            raise NoGuide("The loaded build guide has no passive tree. Mobalytics, Maxroll and Path of Building guides have one.")
        return Guide(passives, build.source, self.tree, build.url), build

    def _have(self, state: dict, cls: Optional[str], asc: Optional[str]) -> set[int]:
        tree = self.tree
        have = {n for n in state.get("allocated") or [] if n in tree.nodes}
        for start in (tree.start_of(cls), tree.ascendancy_start(asc)):
            if start is not None:
                have.add(start)
        return have

    def _target(
        self, target: int, path: list[int], have: set[int], taken: set[int], cls, asc, region
    ) -> Poe2TreeTarget:
        tree = self.tree
        api = lambda n: _api_node(tree, tree.nodes[n], cls, asc)  # noqa: E731
        node = tree.nodes[target]
        start = tree.path_start(taken, path) if path else None
        landmarks = [
            tree.nodes[n] for n in have
            if tree.nodes[n].ascendancy == region
            and (tree.nodes[n].kind in LANDMARK_KINDS or n == tree.ascendancy_start(asc))
        ]  # fmt: skip
        landmark = None
        if landmarks:
            near = min(landmarks, key=lambda n: tree.distance(n, node))
            landmark = Poe2TreeLandmark(
                node=api(near.id),
                direction=tree.direction(near, node),
                distance=round(tree.distance(near, node)),
            )
        out = Poe2TreeTarget(
            node=api(target),
            path=[api(n) for n in path],
            from_node=api(start) if start is not None else None,
            landmark=landmark,
            description="",
        )
        out.description = describe(out)
        return out

    def next(self, count: int = 1, remember: bool = False) -> Poe2TreeNext:
        """The guide's next `count` main tree nodes the player lacks (earlier
        ones count as taken for later paths), and the next ascendancy node.
        With `remember` the named points are what `confirm_suggested` takes."""
        count = max(1, min(int(count), MAX_COUNT))
        guide, build = self._guide()
        tree = self.tree
        state = self._copy()
        cls, asc = self._who(state)
        have = self._have(state, cls, asc)
        main_guide = guide.main

        taken = set(have)
        targets: list[Poe2TreeTarget] = []
        ordered = [n for n in guide.ordered if n not in taken]
        skipped: set[int] = set()
        while len(targets) < count:
            best, came = tree.search(taken, None, main_guide)
            pick = next((n for n in ordered if n not in taken and n not in skipped and n in came), None)
            if pick is None:
                rest = [n for n in guide.rest if n not in taken and n in best and n not in skipped]
                pick = min(rest, key=lambda n: best[n]) if rest else None
            if pick is None:
                break
            path = tree.route(came, taken, pick)
            if not path:
                skipped.add(pick)
                continue
            targets.append(self._target(pick, path, have, taken, cls, asc, None))
            taken |= set(path)

        ascendancy = None
        if asc is not None:
            asc_nodes = [n for n in guide.ascendancy if tree.nodes[n].ascendancy == asc and n not in have]
            if asc_nodes:
                best, came = tree.search(have, asc, guide.ascendancy)
                pick = next((n for n in asc_nodes if n in came), None)
                path = tree.route(came, have, pick) if pick is not None else None
                if path:
                    ascendancy = self._target(pick, path, have, have, cls, asc, asc)

        if remember:
            with self._lock:
                self._suggested = [p.id for t in targets for p in t.path]
        return Poe2TreeNext(
            targets=targets,
            ascendancy=ascendancy,
            remaining=len([n for n in main_guide if n not in have]),
            class_name=cls,
            ascendancy_name=asc,
            guide_title=build.title,
            known_tree=bool(state.get("allocated")),
            points=self._points(state),
        )

    def view(self, center: Optional[int] = None, radius: Optional[int] = None) -> Poe2TreeView:
        """The tree around a node (default: the first next target, else the
        class start), with flags for drawing."""
        tree = self.tree
        radius = max(100, min(int(radius or DEFAULT_RADIUS), MAX_RADIUS))
        state = self._copy()
        cls, asc = self._who(state)
        have = self._have(state, cls, asc)
        guide_nodes: set[int] = set()
        next_ids: set[int] = set()
        path_ids: set[int] = set()
        try:
            guide, _ = self._guide()
            guide_nodes = guide.main | set(guide.ascendancy)
            found = self.next(VIEW_TARGETS)
            for t in found.targets + ([found.ascendancy] if found.ascendancy else []):
                next_ids.add(t.node.id)
                path_ids |= {p.id for p in t.path}
            if center is None and found.targets:
                center = found.targets[0].node.id
        except NoGuide:
            pass
        if center is None or center not in tree.nodes:
            center = tree.start_of(cls) if center is None else None
        if center is None:
            raise UnknownNodes("No node to centre on: pass one on the passive tree, or load a build.")
        middle = tree.nodes[center]
        inside = {n.id for n in tree.around(middle.x, middle.y, radius)}
        shown = set(inside)
        edges: dict[tuple[int, int], Poe2TreeEdge] = {}
        for n in inside:
            for nb in tree.nodes[n].neighbours:
                if nb not in tree.nodes or tree.nodes[nb].ascendancy != tree.nodes[n].ascendancy:
                    continue
                a, b = sorted((n, nb))
                if (a, b) not in edges:
                    arc = tree.arcs.get((a, b))
                    edges[(a, b)] = Poe2TreeEdge(
                        a=a, b=b, arc=list(arc) if arc else None, allocated=a in have and b in have
                    )
                    shown.add(nb)
        nodes = []
        for n in sorted(shown):
            base = _api_node(tree, tree.nodes[n], cls, asc)
            nodes.append(
                Poe2TreeViewNode(
                    **base.model_dump(),
                    allocated=n in have,
                    target=n in guide_nodes,
                    next=n in next_ids,
                    path=n in path_ids,
                )
            )
        return Poe2TreeView(
            center_x=middle.x, center_y=middle.y, radius=radius, center_node=center,
            nodes=nodes, edges=list(edges.values()), credit=CREDIT,
        )  # fmt: skip
