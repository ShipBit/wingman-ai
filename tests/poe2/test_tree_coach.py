"""The passive tree coach on a small tree of its own: positions from the
export, paths, the guide's next nodes, ascendancy nodes kept apart, the
player's tree from a Mobalytics character, confirmed points and the view."""

import asyncio
import importlib.util
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.enums import Poe2BuildSource, Poe2TreeNodeKind
from api.interface import Poe2BuildPassives, Poe2PassiveNode
from services.poe2 import build_guide
from services.poe2.api import create_router
from services.poe2.passive_tree import PassiveTree
from services.poe2.storage import Storage
from services.poe2.tree_coach import Guide, NoGuide, TreeCoach
from tests.support import give_poe2_build

REPO = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))


def _node(name, kind, x, y, links, stats=(), asc=None, arc=None):
    node = {"n": name, "k": kind, "s": list(stats), "x": x, "y": y, "c": links}
    if asc:
        node["a"] = asc
    if arc:
        node["arc"] = arc
    return node


# Up is a smaller y. 1 is the Warrior's start; 9 is a mastery that would be a
# shortcut to Brutal; 7 an off-guide detour as long as the guide's way.
SMALL_TREE = {
    "nodes": {
        "1": _node("WARRIOR", "start", 0, 0, [2, 5, 9, 20]),
        "2": _node("Melee Damage", "normal", 0, -100, [1, 3, 7], ["10% increased Melee Damage"]),
        "3": _node("Stun", "normal", 0, -200, [2, 4], ["15% increased Stun Buildup"]),
        "4": _node("Brutal", "notable", 0, -300, [3, 7, 9], ["30% increased Melee Damage", "+10 to Strength"]),
        "5": _node("Armour", "normal", 100, 0, [1, 6], ["15% increased Armour"], arc={"6": [150, 50]}),
        "6": _node("Relentless", "notable", 200, 0, [5, 10], ["Regenerate 1% of Life per second"]),
        "7": _node("Mana", "normal", -100, -200, [2, 4], ["10% increased maximum Mana"]),
        "9": _node("Mace Mastery", "mastery", 0, -150, [1, 4]),
        "10": _node("Resolute Technique", "keystone", 300, 0, [6], ["Your hits can't be evaded"]),
        "20": _node("Titan", "normal", 1000, 1000, [1, 21], asc="Titan"),
        "21": _node("Stone Skin", "normal", 1000, 900, [20, 22], ["+50 to Armour"], asc="Titan"),
        "22": _node("Mountain", "notable", 1000, 800, [21], ["10% more Maximum Life"], asc="Titan"),
    },
    "classes": {"Warrior": {"start": 1, "ascendancies": ["Titan"]}},
    "ascendancies": {"Titan": {"class": "Warrior", "start": 20}},
    "overrides": {"Titan": {"5": {"n": "Titanic Armour", "s": ["25% increased Armour"]}}},
}


@pytest.fixture
def tree():
    return PassiveTree.from_data(SMALL_TREE)


def _passives(priority=(), allocated=(), ascendancy=()):
    return Poe2BuildPassives(
        allocated=list(allocated),
        priority=[Poe2PassiveNode(id=n) for n in priority],
        ascendancy=[Poe2PassiveNode(id=n) for n in ascendancy],
    )


def _build(passives, source=Poe2BuildSource.MOBALYTICS):
    return build_guide.BuildProfile(
        url="https://example.com/guide", title="Test guide", items=[], source=source,
        class_name="Warrior", ascendancy="Titan", passives=passives,
    )  # fmt: skip


MOBALYTICS_GUIDE = _passives(priority=[4, 6], allocated=[2, 3, 4, 5, 6, 10], ascendancy=[22, 21])


@pytest.fixture
def coach(tree, tmp_path):
    holder = SimpleNamespace(build=_build(MOBALYTICS_GUIDE), levels=[], sent=[])
    c = TreeCoach(
        Storage(str(tmp_path / "poe2")), lambda: holder.build, lambda: holder.levels,
        holder.sent.append, tree=lambda: tree,
    )  # fmt: skip
    c.holder = holder
    return c


# --- data ----------------------------------------------------------------------------


def _script():
    spec = importlib.util.spec_from_file_location("poe2_passive_tree", os.path.join(REPO, "scripts", "poe2_passive_tree.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_keeps_the_exports_positions_and_computes_missing_ones():
    export = {
        "groups": {"7": {"x": 1000, "y": 2000, "orbits": [1], "nodes": ["11", "12"]}},
        "nodes": {
            "root": {"group": 0, "orbit": 0, "orbitIndex": 0, "out": ["10"], "in": []},
            "10": {"skill": 10, "name": "WARRIOR", "classStartIndex": [0], "stats": [], "group": 7,
                   "orbit": 0, "orbitIndex": 0, "x": 990.4, "y": 2000.2, "out": ["11"], "in": []},
            # orbit 1 has 12 places: index 3 is a quarter turn, to the right.
            "11": {"skill": 11, "name": "Hits", "isNotable": True, "group": 7, "orbit": 1, "orbitIndex": 3,
                   "stats": ["[Hit|Hits] deal 10% more [Physical] Damage"], "out": ["12"], "in": ["10"],
                   "connections": [{"to": "12", "orbit": 2, "orbitX": 1000.4, "orbitY": 2000.6}]},
            "12": {"skill": 12, "name": "Ascend", "ascendancyId": "Warrior1", "isAscendancyStart": True,
                   "group": 7, "orbit": 1, "orbitIndex": 6, "stats": [], "out": [], "in": ["11"]},
        },
        "classes": [{"name": "Warrior", "ascendancies": [{"id": "Warrior1", "name": "Titan"}]}],
        "skillOverrides": {},
    }  # fmt: skip
    out = _script().derive(export)
    nodes = out["nodes"]
    assert "root" not in nodes
    assert (nodes["10"]["x"], nodes["10"]["y"]) == (990, 2000)
    assert (nodes["11"]["x"], nodes["11"]["y"]) == (1082, 2000)
    assert (nodes["12"]["x"], nodes["12"]["y"]) == (1000, 2082)  # half a turn: below
    assert nodes["11"]["s"] == ["Hits deal 10% more Physical Damage"]
    assert nodes["11"]["k"] == "notable" and nodes["10"]["k"] == "start"
    assert nodes["11"]["c"] == [10, 12] and nodes["11"]["arc"] == {"12": [1000, 2001]}
    assert nodes["12"]["a"] == "Titan"
    assert out["classes"]["Warrior"] == {"start": 10, "ascendancies": ["Titan"]}
    assert out["ascendancies"]["Titan"] == {"class": "Warrior", "start": 12}


def test_the_bundled_tree_loads_with_class_starts():
    from services.poe2 import passive_tree

    tree = passive_tree.bundled()
    assert len(tree.nodes) > 4000
    for name, info in tree.classes.items():
        assert tree.nodes[info["start"]].kind == "start", name


# --- paths and directions ---------------------------------------------------------------


def test_the_way_keeps_to_the_guide_and_never_through_a_mastery(tree):
    assert tree.path({1}, 4, preferred={2, 3, 4}) == [2, 3, 4]
    assert tree.path({1}, 4, preferred={2, 7, 4}) == [2, 7, 4]
    assert tree.path({1, 2, 3}, 4) == [4]
    assert tree.path({1, 4}, 4) == []


def test_ascendancy_paths_stay_in_the_ascendancy(tree):
    assert tree.path({1}, 22) is None
    assert tree.path({1, 20}, 22) == [21, 22]
    assert tree.path({20}, 2) is None


def test_directions_are_screen_directions(tree):
    start = tree.nodes[1]
    assert tree.direction(start, tree.nodes[4]) == "up"
    assert tree.direction(start, tree.nodes[6]) == "right"
    assert tree.direction(start, tree.nodes[7]) == "up-left"
    assert tree.direction(tree.nodes[6], start) == "left"


# --- the guide ---------------------------------------------------------------------------


def test_the_guide_splits_order_rest_and_ascendancy(tree):
    guide = Guide(MOBALYTICS_GUIDE, Poe2BuildSource.MOBALYTICS, tree)
    assert guide.ordered == [4, 6] and guide.rest == [2, 3, 5, 10] and guide.ascendancy == [22, 21]
    # Path of Building and Maxroll mix ascendancy nodes into the tree.
    pob = Guide(_passives(allocated=[2, 21, 4, 22, 1]), Poe2BuildSource.POB, tree)
    assert pob.ordered == [] and pob.rest == [2, 4] and pob.ascendancy == [21, 22]
    maxroll = Guide(_passives(priority=[5, 21, 6, 2]), Poe2BuildSource.MAXROLL, tree)
    assert maxroll.ordered == [5, 6, 2] and maxroll.ascendancy == [21]


def test_next_nodes_follow_the_priority_then_the_nearest_rest(coach):
    found = coach.next(3)
    assert [t.node.name for t in found.targets] == ["Brutal", "Relentless", "Resolute Technique"]
    assert [p.id for p in found.targets[0].path] == [2, 3, 4]
    assert [p.id for p in found.targets[1].path] == [5, 6]  # Brutal's way counts as taken
    assert found.targets[1].path[0].name == "Titanic Armour"  # the Titan sees another passive there
    assert found.remaining == 6 and found.known_tree is False
    assert found.class_name == "Warrior" and found.ascendancy_name == "Titan"
    brutal = found.targets[0]
    assert brutal.from_node.kind == Poe2TreeNodeKind.START and brutal.landmark.direction == "up"
    assert brutal.description == "Brutal (notable), 3 points up of Class start; on the way: Melee Damage, Stun"
    assert found.ascendancy.node.name == "Mountain" and [p.id for p in found.ascendancy.path] == [21, 22]


def test_allocated_nodes_are_skipped_and_landmarks_are_the_nearest_notable(coach):
    coach.allocate([2, 3, 4])
    found = coach.next(1)
    relentless = found.targets[0]
    assert relentless.node.name == "Relentless" and found.known_tree
    assert relentless.landmark.node.name == "Class start" and relentless.landmark.direction == "right"
    coach.allocate([5, 6])
    found = coach.next(1)
    assert found.targets[0].node.name == "Resolute Technique"
    assert found.targets[0].landmark.node.name == "Relentless" and found.targets[0].landmark.direction == "right"
    coach.allocate([10, 20, 21, 22])
    found = coach.next(2)
    assert found.targets == [] and found.ascendancy is None and found.remaining == 0


def test_a_mobalytics_character_page_has_no_order_and_names_no_ascendancy(coach):
    build = _build(_passives(priority=[6, 4], allocated=[2, 3, 4, 5, 6], ascendancy=[21]))
    build.url, build.ascendancy = "https://mobalytics.gg/poe-2/profile/x/characters/Smasher", None
    coach.holder.build = build
    found = coach.next(2)
    assert [t.node.id for t in found.targets] == [2, 3]  # nearest first, not Relentless first
    assert found.ascendancy_name == "Titan" and found.ascendancy.node.id == 21


def test_maxroll_history_is_taken_in_order(coach):
    coach.holder.build = _build(_passives(priority=[5, 2, 6, 3]), Poe2BuildSource.MAXROLL)
    assert [t.node.id for t in coach.next(4).targets] == [5, 2, 6, 3]


def test_no_guide_says_so(coach):
    coach.holder.build = None
    with pytest.raises(NoGuide):
        coach.next()
    coach.holder.build = _build(None)
    with pytest.raises(NoGuide):
        coach.next()


# --- the player's tree -------------------------------------------------------------------

CHARACTER = {
    "passiveTree": {
        "mainTree": {"selectedSlugs": ["node-2", "node-3", "node-999999"]},
        "ascendancyTree": {"selectedSlugs": ["node-21"]},
        "set1Tree": {"selectedSlugs": ["node-10"]},
    },
    "meta": {"name": "Smasher", "class": "Warrior", "ascendancy": "Titan", "level": 20},
}


def test_confirmed_points_count_and_undo_takes_them_back(coach):
    coach.import_current({"allocated": [2]})
    coach.allocate([3, 4])
    state = coach.allocate([2], allocated=False)
    assert state.allocated == [3, 4] and state.confirmed == [3, 4] and state.can_undo
    assert coach.undo().allocated == [3, 4, 2]
    assert coach.undo().allocated == [2] and coach.undo() is None
    assert [s.allocated for s in coach.holder.sent] == [[2], [2, 3, 4], [3, 4], [3, 4, 2], [2]]


def test_points_come_from_the_level_and_the_quest_points(coach):
    coach.import_current({"allocated": [1, 2, 3, 21], "level": 10})
    points = coach.set_quest_points(2).points
    assert (points.level, points.level_source, points.total, points.spent, points.available) == (10, "import", 11, 2, 9)
    coach.holder.levels = [("Smasher", "Titan", 30)]
    assert coach.state().points.level == 30 and coach.state().points.available == 29


def test_saying_done_takes_the_points_named_last(coach):
    assert coach.confirm_suggested() is None
    coach.next(1, remember=True)
    assert coach.confirm_suggested() == [2, 3, 4]
    assert coach.next(1).targets[0].node.name == "Relentless"


def test_the_view_marks_what_to_draw(coach):
    coach.allocate([2])
    view = coach.view(center=1, radius=150)
    by_id = {n.id: n for n in view.nodes}
    assert {1, 2, 5, 9, 7, 3, 6, 4}.issubset(by_id)  # the far ends of edges are in
    assert 20 not in by_id  # the ascendancy is drawn apart
    assert by_id[2].allocated and by_id[4].next and by_id[3].path and by_id[3].target
    assert by_id[1].allocated and not by_id[7].target
    arc = next(e for e in view.edges if (e.a, e.b) == (5, 6))
    assert arc.arc == [150, 50] and not arc.allocated
    assert next(e for e in view.edges if (e.a, e.b) == (1, 2)).allocated
    assert "Grinding Gear Games" in view.credit
    assert coach.view().center_node == 4  # the first next target


# A second class, to tell characters apart.
SMALL_TREE_TWO = {
    **SMALL_TREE,
    "nodes": {
        **SMALL_TREE["nodes"],
        "30": _node("DRUID", "start", -1000, 0, [31]),
        "31": _node("Shapeshift", "normal", -1100, 0, [30]),
        "40": _node("Shaman", "normal", -2000, 1000, [], asc="Shaman"),
    },
    "classes": {**SMALL_TREE["classes"], "Druid": {"start": 30, "ascendancies": ["Shaman"]}},
    "ascendancies": {**SMALL_TREE["ascendancies"], "Shaman": {"class": "Druid", "start": 40}},
}


@pytest.fixture
def two(tmp_path):
    tree = PassiveTree.from_data(SMALL_TREE_TWO)
    holder = SimpleNamespace(build=_build(MOBALYTICS_GUIDE), levels=[], sent=[])
    c = TreeCoach(
        Storage(str(tmp_path / "poe2")), lambda: holder.build, lambda: holder.levels,
        holder.sent.append, tree=lambda: tree,
    )  # fmt: skip
    c.holder = holder
    return c


def test_another_characters_level_up_changes_neither_class_nor_level(two):
    two.holder.levels = [("Leafy", "Shaman", 63)]
    found = two.next(1)
    assert (found.class_name, found.ascendancy_name) == ("Warrior", "Titan")
    assert found.targets[0].path[0].id == 2  # from the guide's class start, not the Druid's
    assert found.points.level is None and found.points.available is None
    assert "doesn't know the player's level or passive tree" in found.points.note
    assert "Leafy, level 63 Shaman" in found.points.note


def test_the_guides_class_picks_its_characters_level_among_several(two):
    two.holder.levels = [("Leafy", "Shaman", 63), ("Smasher", "Titan", 12)]
    points = two.state().points
    assert (points.level, points.level_source, points.character_name, points.note) == (12, "client_log", "Smasher", None)


def test_an_imported_characters_name_must_match_client_txt(two):
    two.import_current({"source": "mobalytics", "character_name": "Smasher", "class_name": "Warrior",
                        "ascendancy": "Titan", "level": 20, "allocated": [2, 3]})  # fmt: skip
    two.holder.levels = [("Other", "Titan", 50)]
    points = two.state().points
    assert (points.level, points.level_source, points.note) == (20, "import", None)
    two.holder.levels = [("Other", "Titan", 50), ("smasher", "Titan", 24)]
    assert two.state().points.level == 24  # switching back finds its own level


def test_an_import_without_a_name_takes_its_class_at_its_level_or_above(two):
    two.import_current({"source": "pob", "class_name": "Warrior", "level": 20, "allocated": [2]})
    two.holder.levels = [("Leafy", "Shaman", 63), ("Old", "Warrior", 8)]
    assert two.state().points.level_source == "import"
    two.holder.levels = [("Leafy", "Shaman", 63), ("Smasher", "Warrior", 21)]
    assert two.state().points.level == 21


def test_the_guides_class_wins_over_the_imported_and_the_log(two):
    two.import_current({"source": "mobalytics", "character_name": "Leafy", "class_name": "Druid",
                        "ascendancy": "Shaman", "allocated": [31]})  # fmt: skip
    two.holder.levels = [("Leafy", "Shaman", 63)]
    state = two.state()
    assert (state.class_name, state.ascendancy) == ("Warrior", "Titan")
    assert state.points.level == 63  # the imported character's own level still counts
    two.holder.build = None
    assert (two.state().class_name, two.state().ascendancy) == ("Druid", "Shaman")


def test_the_skill_says_the_level_is_unknown(two):
    from skills.path_of_exile_2_coach.main import answer

    two.holder.levels = [("Leafy", "Shaman", 63)]
    text = answer(two.next(1), 1)
    assert text.startswith("The coach doesn't know the player's level or passive tree yet")
    assert "The way is counted from the Warrior class start." in text and "Points free" not in text


# --- API and events -------------------------------------------------------------------------


@pytest.fixture
def api(service, tree):
    service.tree._tree = lambda: tree
    app = FastAPI()
    app.include_router(create_router(lambda: service))
    return TestClient(app)


def test_a_mobalytics_character_is_the_current_tree(api, service):
    answer = api.post("/poe2/tree/current", json={"url": "https://mobalytics.gg/poe-2/profile/x", "data": CHARACTER})
    assert answer.status_code == 200
    state = answer.json()
    # Unknown nodes and the weapon set's nodes are left out.
    assert state["allocated"] == [2, 3, 21] and state["source"] == "mobalytics"
    assert state["class_name"] == "Warrior" and state["ascendancy"] == "Titan"
    assert state["points"]["available"] == 17
    assert type(service.sent[-1]).__name__ == "Poe2TreeChangedCommand"
    assert api.get("/poe2/tree/current").json()["allocated"] == [2, 3, 21]
    assert api.post("/poe2/tree/current", json={"data": {"equipment": {}}}).status_code == 422


def test_next_and_allocate_over_the_api(api, service):
    assert api.get("/poe2/tree/next").status_code == 404  # no build
    give_poe2_build(service, _build(MOBALYTICS_GUIDE))
    found = api.get("/poe2/tree/next", params={"count": 2}).json()
    assert [t["node"]["name"] for t in found["targets"]] == ["Brutal", "Relentless"]
    assert api.post("/poe2/tree/allocate", json={"node_ids": [2, 3, 4]}).json()["confirmed"] == [2, 3, 4]
    assert api.post("/poe2/tree/allocate", json={"node_ids": [424242]}).status_code == 404
    assert api.post("/poe2/tree/undo").json()["allocated"] == []
    assert api.post("/poe2/tree/undo").status_code == 404
    assert api.put("/poe2/tree/points", json={"quest_points": 3}).json()["quest_points"] == 3
    assert api.get("/poe2/tree/view", params={"center": 424242}).status_code == 404
    assert api.get("/poe2/tree/view", params={"radius": 120}).json()["center_node"] == 4
    service.show_tree(service.tree.next(2))
    shown = service.sent[-1]
    assert type(shown).__name__ == "Poe2ShowTreeCommand"
    assert (shown.center, shown.node_ids, shown.path_ids) == (4, [4, 6], [2, 3, 4, 5, 6])


# --- the skill ------------------------------------------------------------------------------


def test_the_skill_names_the_next_point_and_shows_the_tree(coach):
    from skills.path_of_exile_2_coach.main import PathOfExile2Coach

    shown = []

    async def next_passives(count):
        return coach.next(count, remember=True)

    async def confirm_passives():
        return coach.confirm_suggested()

    skill = object.__new__(PathOfExile2Coach)
    skill.retrieve_custom_property_value = lambda prop, errors: None
    skill.log = SimpleNamespace(warning=lambda *a, **k: None)
    skill.wingman = SimpleNamespace(
        poe2=SimpleNamespace(next_passives=next_passives, confirm_passives=confirm_passives, show_tree=shown.append)
    )
    coach.holder.levels = [("Smasher", "Warrior", 5)]
    text = asyncio.run(skill.next_passive_points())
    assert text.startswith("The player's current tree is unknown, so the way is counted from the Warrior class start")
    assert "Next: Brutal (notable), 3 points up of Class start" in text
    assert "Brutal gives: 30% increased Melee Damage; +10 to Strength." in text
    assert "Next ascendancy point" in text and "Points free: 4 of 4" in text
    assert shown[0].targets[0].node.id == 4
    text = asyncio.run(skill.next_passive_points(count=2, done=True))
    assert text.startswith("Marked 3 points as taken.") and "Next: Relentless (notable)" in text
    assert "Then: Resolute Technique (keystone), 1 point on from Relentless, right of Class start." in text
    assert "Points free: 1 of 4" in text
