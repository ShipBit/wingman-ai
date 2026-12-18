"""Passive points the player allocates or refunds in game, read from
Client.txt, confirm themselves in the active character's tree."""

import copy
import os

import pytest

from api.interface import Poe2Settings
from services.poe2.client_log import ClientLogWatcher, parse_line
from services.poe2.passive_tree import PassiveTree, bundled
from tests.poe2.conftest import FIXTURES
from tests.poe2.test_tree_coach import MOBALYTICS_GUIDE, SMALL_TREE, _build
from tests.support import give_poe2_build

TEXT_IDS = {"2": "melee1", "3": "stun1", "4": "brutal1", "5": "armour1_"}


def _lines() -> list[str]:
    with open(os.path.join(FIXTURES, "client-passives.txt"), "r", encoding="utf-8") as f:
        return f.read().splitlines()


@pytest.fixture
def tree():
    data = copy.deepcopy(SMALL_TREE)
    for key, text_id in TEXT_IDS.items():
        data["nodes"][key]["i"] = text_id
    return PassiveTree.from_data(data)


@pytest.fixture
def kessa(service, tree):
    """Kessa is active, with a guide; the watcher follows the fixture's lines
    as they come (nothing primed)."""
    service.tree._tree = lambda: tree
    service.characters.create("Kessa", "Mercenary", None)
    give_poe2_build(service, _build(MOBALYTICS_GUIDE))
    watcher = ClientLogWatcher(service._on_log_event, known=service.characters.is_known)
    service.client_log = watcher
    service.sent.clear()
    return watcher


def _tree_events(service) -> list:
    return [c for c in service.sent if getattr(c, "command", None) == "poe2_tree_changed"]


def test_the_lines_are_parsed():
    lines = _lines()
    taken = parse_line(lines[7])
    assert (taken.type, taken.passive_id, taken.message) == ("passive_allocated", "melee1", "Melee Damage")
    refund = parse_line(lines[11])
    assert (refund.type, refund.passive_id, refund.message) == ("passive_unallocated", "stun1", "Stun")
    # A chat message quoting the line is not one.
    assert parse_line(lines[9]) is None


def test_the_logged_id_is_the_exports_text_id():
    """The real log's ids (checked on a Steam macOS Client.txt) name the
    bundled tree's nodes by the export's `id`, not the numeric skill id."""
    tree = bundled()
    for text_id, name in [
        ("strength37", "Attribute"),
        ("projectiles28_", "Ricochet"),
        ("AscendancyDuelist1ThreeWeaponSetsNode_", "Manifold Master"),
    ]:
        node = tree.by_text_id(text_id)
        assert node is not None and node.name == name
    assert tree.by_text_id("strength37").id == 63526
    assert tree.by_text_id("no such node") is None


def test_passive_lines_go_to_the_sessions_character_only(service):
    seen = []
    watcher = ClientLogWatcher(seen.append)
    for line in _lines():
        watcher.feed(line)
    passives = [(e.type, e.name, e.passive_id) for e in seen if e.type.startswith("passive_")]
    # Before a level-up named the session's character the lines are dropped
    # (armour1_ in the first session, brutal1 in the second).
    assert passives == [
        ("passive_allocated", "Kessa", "melee1"),
        ("passive_allocated", "Kessa", "stun1"),
        ("passive_allocated", "Kessa", "strength999"),
        ("passive_unallocated", "Kessa", "stun1"),
        ("passive_allocated", "Kessa", "armour1_"),
        ("passive_allocated", "Bramble", "brutal1"),
    ]


def test_the_first_read_never_replays_old_passives(service, tmp_path):
    seen = []
    log = tmp_path / "Client.txt"
    log.write_text("\n".join(_lines()) + "\n", encoding="utf-8")
    watcher = ClientLogWatcher(seen.append, str(log))
    watcher._prime(log)
    assert not [e for e in seen if e.type.startswith("passive_")]
    assert watcher.own.current == "Bramble"


def test_the_active_characters_points_confirm_themselves(service, kessa):
    for line in _lines()[:13]:
        kessa.feed(line)
    state = service.tree.state()
    # melee1 and armour1_ taken, stun1 taken and refunded, the unknown id skipped.
    assert state.allocated == [2, 5] and state.confirmed == [2, 5]
    # The game said so: nothing for undo, and the coach moves on by itself.
    assert not state.can_undo
    # Each change goes out (the first is Kessa's level-up: more points).
    assert [e.state.allocated for e in _tree_events(service)] == [[], [2], [2, 3], [2], [2, 5]]
    found = service.tree.next()
    assert found.targets[0].node.id == 4  # Brutal, via Stun
    assert [p.id for p in found.targets[0].path] == [3, 4]


def test_another_characters_points_change_nothing(service, kessa):
    """Bramble plays (auto-switch off): Kessa's tree stays as it is."""
    service.update_settings(Poe2Settings(auto_switch_character=False))
    service.sent.clear()
    for line in _lines()[13:]:
        kessa.feed(line)
    assert service.characters.active().name == "Kessa"
    assert service.tree.state().allocated == []
    # Bramble's level-up still tells the client; no point changed.
    assert all(e.state.allocated == [] for e in _tree_events(service))


def test_switched_off_the_lines_are_ignored(service, kessa):
    service.update_settings(Poe2Settings(auto_confirm_passives=False))
    for line in _lines()[:13]:
        kessa.feed(line)
    assert service.tree.state().allocated == []


def test_a_logged_point_is_no_longer_waiting_for_done(service, kessa):
    service.tree.next(count=2, remember=True)  # names Stun and Brutal's way
    for line in _lines()[:9]:  # Melee Damage and Stun taken in game
        kessa.feed(line)
    assert service.tree.confirm_suggested() is not None
    state = service.tree.state()
    assert 3 in state.allocated
    # Only what the player confirmed by "done" can be undone.
    assert service.tree.undo() is not None
    assert 3 in service.tree.state().allocated and 2 in service.tree.state().allocated
