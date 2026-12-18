"""The passive tree as a graph: GGG's official export, reduced by
scripts/poe2_passive_tree.py to `data/passive-tree.json.gz` (names, kinds,
stat lines, positions, neighbours, class starts, ascendancies).

Pure data and geometry, nothing fetched: shortest paths over the connections,
nodes around a point and directions in screen terms. The coach's state and
the guide's order are in tree_coach.py.

Positions are the export's: y grows downward, as on screen, so "up" is a
smaller y. The main tree and each ascendancy are separate graphs (their
starts are linked in the export, but points never flow across); masteries
carry no stats in PoE2 and are never stepped through.
"""

from __future__ import annotations

import gzip
import heapq
import json
import math
import os
import threading
from dataclasses import dataclass, field
from typing import Iterable, Optional

DATA_FILE = os.path.join(os.path.dirname(__file__), "data", "passive-tree.json.gz")
SOURCE = "https://github.com/grindinggear/poe2-skilltree-export"
CREDIT = "Passive tree data © Grinding Gear Games, from their official export."

KINDS = ("normal", "notable", "keystone", "mastery", "jewel", "attribute", "start")
LANDMARK_KINDS = ("notable", "keystone", "jewel", "start")
OFF_GUIDE_COST = 3
"""A node the guide does not take costs this much on a path, one it takes 1:
paths keep to the guide's route unless another is much shorter."""

_DIRECTIONS = ("right", "down-right", "down", "down-left", "left", "up-left", "up", "up-right")

_lock = threading.Lock()
_loaded: Optional["PassiveTree"] = None


@dataclass(frozen=True)
class TreeNode:
    id: int
    name: str
    kind: str
    stats: tuple[str, ...]
    x: int
    y: int
    neighbours: tuple[int, ...]
    ascendancy: Optional[str] = None
    """The ascendancy's name for ascendancy nodes, None on the main tree."""
    text_id: Optional[str] = None
    """The export's text id ("strength37"): Client.txt logs it when the
    player allocates or refunds the node."""


@dataclass
class PassiveTree:
    nodes: dict[int, TreeNode]
    classes: dict[str, dict] = field(default_factory=dict)
    """Class name -> {"start": node id, "ascendancies": [names]}."""
    ascendancies: dict[str, dict] = field(default_factory=dict)
    """Ascendancy name -> {"class": class name, "start": node id}."""
    overrides: dict[str, dict] = field(default_factory=dict)
    """Class or ascendancy name -> {node id (str): {"n", "s"}}."""
    arcs: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    """(low id, high id) -> arc centre, for edges the game draws curved."""
    commit: Optional[str] = None
    _text_ids: Optional[dict[str, TreeNode]] = field(default=None, repr=False, compare=False)

    @classmethod
    def from_data(cls, data: dict) -> "PassiveTree":
        nodes: dict[int, TreeNode] = {}
        arcs: dict[tuple[int, int], tuple[int, int]] = {}
        for key, n in (data.get("nodes") or {}).items():
            node_id = int(key)
            nodes[node_id] = TreeNode(
                id=node_id,
                name=n.get("n") or "",
                kind=n.get("k") or "normal",
                stats=tuple(n.get("s") or ()),
                x=int(n.get("x") or 0),
                y=int(n.get("y") or 0),
                neighbours=tuple(int(c) for c in n.get("c") or ()),
                ascendancy=n.get("a"),
                text_id=n.get("i"),
            )
            for other, centre in (n.get("arc") or {}).items():
                a, b = sorted((node_id, int(other)))
                arcs[(a, b)] = (int(centre[0]), int(centre[1]))
        return cls(
            nodes=nodes,
            classes=data.get("classes") or {},
            ascendancies=data.get("ascendancies") or {},
            overrides=data.get("overrides") or {},
            arcs=arcs,
            commit=data.get("commit"),
        )

    # --- lookups --------------------------------------------------------------------

    def get(self, node_id: int) -> Optional[TreeNode]:
        return self.nodes.get(node_id)

    def by_text_id(self, text_id: str) -> Optional[TreeNode]:
        """The node Client.txt names by its text id ("strength37")."""
        if self._text_ids is None:
            self._text_ids = {n.text_id: n for n in self.nodes.values() if n.text_id}
        return self._text_ids.get(text_id)

    def class_of(self, name: Optional[str]) -> Optional[str]:
        """The class for a class or ascendancy name ("Titan" -> "Warrior")."""
        if not name:
            return None
        n = name.strip().casefold()
        for class_name in self.classes:
            if class_name.casefold() == n:
                return class_name
        for asc, info in self.ascendancies.items():
            if asc.casefold() == n:
                return info.get("class")
        return None

    def ascendancy_name(self, name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        n = name.strip().casefold()
        return next((a for a in self.ascendancies if a.casefold() == n), None)

    def start_of(self, class_name: Optional[str]) -> Optional[int]:
        info = self.classes.get(self.class_of(class_name) or "")
        return info.get("start") if info else None

    def ascendancy_start(self, ascendancy: Optional[str]) -> Optional[int]:
        info = self.ascendancies.get(self.ascendancy_name(ascendancy) or "")
        return info.get("start") if info else None

    def shown(self, node: TreeNode, class_name: Optional[str], ascendancy: Optional[str]) -> TreeNode:
        """The node as the character sees it: some classes see another
        passive on a node (the Witch's "Spell Damage" is "Spell and Minion
        Damage"); the ascendancy's own override wins."""
        for who in (ascendancy, self.class_of(class_name)):
            o = (self.overrides.get(who or "") or {}).get(str(node.id))
            if o:
                return TreeNode(
                    id=node.id, name=o.get("n") or node.name, kind=node.kind,
                    stats=tuple(o.get("s") or node.stats), x=node.x, y=node.y,
                    neighbours=node.neighbours, ascendancy=node.ascendancy,
                )  # fmt: skip
        return node

    def split(self, node_ids: Iterable[int]) -> tuple[list[int], list[int]]:
        """(main tree, ascendancy) ids, unknown ids dropped, order kept."""
        main, asc = [], []
        for n in node_ids:
            node = self.nodes.get(n)
            if node is None:
                continue
            (asc if node.ascendancy else main).append(n)
        return main, asc

    # --- paths ----------------------------------------------------------------------

    def search(
        self, allocated: Iterable[int], region: Optional[str], preferred: Iterable[int] = ()
    ) -> tuple[dict[int, float], dict[int, int]]:
        """Cheapest costs from the allocated nodes of a region (the main tree
        when None, else that ascendancy) to every node of it, and where each
        came from. Nodes in `preferred` (the guide's) cost 1 to take, others
        OFF_GUIDE_COST; masteries are reached but never stepped through."""
        allocated = set(allocated)
        preferred = set(preferred)
        sources = [n for n in allocated if n in self.nodes and self.nodes[n].ascendancy == region]
        best: dict[int, float] = {n: 0.0 for n in sources}
        came: dict[int, int] = {}
        queue = [(0.0, n) for n in sources]
        heapq.heapify(queue)
        while queue:
            cost, current = heapq.heappop(queue)
            if cost > best.get(current, math.inf):
                continue
            node = self.nodes[current]
            if current not in allocated and node.kind == "mastery":
                continue
            for nb in node.neighbours:
                other = self.nodes.get(nb)
                if other is None or nb in allocated or other.ascendancy != region:
                    continue
                # A hair per point, so of two equal routes the shorter wins.
                new = cost + (1.0 if nb in preferred else OFF_GUIDE_COST) + 1e-6
                if new < best.get(nb, math.inf):
                    best[nb] = new
                    came[nb] = current
                    heapq.heappush(queue, (new, nb))
        return best, came

    @staticmethod
    def route(came: dict[int, int], allocated: Iterable[int], target: int) -> Optional[list[int]]:
        """The node ids to take, in order, the target last, from `search`'s map."""
        allocated = set(allocated)
        if target in allocated:
            return []
        if target not in came:
            return None
        out = [target]
        while came.get(out[-1]) is not None and came[out[-1]] not in allocated:
            out.append(came[out[-1]])
        return list(reversed(out))

    def path(
        self, allocated: Iterable[int], target: int, preferred: Iterable[int] = ()
    ) -> Optional[list[int]]:
        """The cheapest way from any allocated node to `target` (see `search`):
        [] when it is allocated, None when no allocated node of its region
        connects to it."""
        goal = self.nodes.get(target)
        if goal is None:
            return None
        allocated = set(allocated)
        _, came = self.search(allocated, goal.ascendancy, preferred)
        return self.route(came, allocated, target)

    def path_start(self, allocated: Iterable[int], path: list[int]) -> Optional[int]:
        """The allocated node the path's first step hangs on."""
        if not path:
            return None
        allocated = set(allocated)
        first = self.nodes.get(path[0])
        if first is None:
            return None
        return next((n for n in first.neighbours if n in allocated), None)

    # --- geometry -------------------------------------------------------------------

    @staticmethod
    def direction(src: TreeNode, dst: TreeNode) -> str:
        """Where dst lies from src on screen: "up", "down-left", ... or "here"."""
        dx, dy = dst.x - src.x, dst.y - src.y
        if math.hypot(dx, dy) < 1:
            return "here"
        angle = math.degrees(math.atan2(dy, dx)) % 360
        return _DIRECTIONS[int((angle + 22.5) // 45) % 8]

    @staticmethod
    def distance(a: TreeNode, b: TreeNode) -> float:
        return math.hypot(a.x - b.x, a.y - b.y)

    def around(self, x: float, y: float, radius: float) -> list[TreeNode]:
        r2 = radius * radius
        return [n for n in self.nodes.values() if (n.x - x) ** 2 + (n.y - y) ** 2 <= r2]


def bundled() -> PassiveTree:
    """Loaded once, on the coach's first use (about 0.2 MB gzip)."""
    global _loaded
    with _lock:
        if _loaded is None:
            with gzip.open(DATA_FILE, "rt", encoding="utf-8") as f:
                _loaded = PassiveTree.from_data(json.load(f))
        return _loaded
