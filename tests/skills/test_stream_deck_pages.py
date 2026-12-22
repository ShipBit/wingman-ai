"""The Stream Deck follows what the player is doing, silently, and never presses a key."""

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest
import yaml

import skills.stream_deck_pages.main as module
from api.interface import SkillConfig
from services.sc_telemetry.situation import MODES, SITUATIONS
from skills.stream_deck_pages.main import OPERATOR_MODES, StreamDeckPages, find_page, wanted_pages
from tests.support import template


def player(mode, situation=None, life=None):
    return {"mode": mode, "situation": situation, "life": life}


STATES = [
    (player(mode, situation), operator_mode)
    for mode in MODES
    for situation in (None, *SITUATIONS[mode])
    for operator_mode in ("", *OPERATOR_MODES)
]
"""Everything Core can say about a player who is alive."""


@pytest.mark.parametrize(
    "now, operator_mode, pages",
    [
        (player("ship"), "flight", ("ship",)),
        (player("ship", "combat"), "combat", ("combat", "ship")),
        (player("ship", "landing"), "flight", ("landing", "ship")),
        (player("ship"), "mining", ("mining", "ship")),
        (player("ship", "combat"), "mining", ("combat", "mining", "ship")),
        (player("turret"), "mining", ("mining", "turret", "ship")),
        (player("ground_vehicle"), "", ("ground_vehicle",)),
        (player("on_foot", "combat"), "", ("on_foot_combat", "on_foot")),
        (player("on_foot", life="dead"), "", ()),
        (None, "", ()),
    ],
)
def test_the_page_follows_what_the_player_does(now, operator_mode, pages):
    assert wanted_pages(now, operator_mode) == pages


def page(name, visible=False, **kwargs):
    return {"id": name or "unnamed", "name": name, "is_visible": visible, "is_folder": False, "is_pinned": False, **kwargs}


def profile(name, *layers):
    return {"id": name, "name": name, "layers": list(layers)}


def test_the_profile_on_the_deck_comes_first_and_names_match_loosely():
    profiles = [profile("Old", page("Combat")), profile("Game", page("Start", True), page("combat "))]

    assert find_page(profiles, ["Combat"]) == ("Game", profiles[1]["layers"][1])


def test_the_next_best_name_counts_when_the_first_has_no_page():
    profiles = [profile("Game", page("Ship"))]

    assert find_page(profiles, ["Mining", "Ship"]) == ("Game", profiles[0]["layers"][0])
    assert find_page(profiles, ["Turret"]) is None


def test_a_profile_can_have_the_name_too_and_keeps_the_page_the_user_picked():
    pinned, first, second = page("", is_pinned=True), page("One"), page("Two")
    mining = profile("Mining", pinned, first, second)

    assert find_page([mining], ["Mining"]) == ("Mining", first)
    second["is_visible"] = True
    assert find_page([mining], ["Mining"]) is None


class Deck:
    """The Stream Deck app's MCP server with one device."""

    def __init__(self):
        self.running = True
        self.calls = []
        self.profiles = [profile("Game", page("Ship", True), page("Combat"), page("Mining"))]

    async def call_server(self, server, tool, arguments):
        assert server == "stream_deck"
        if not self.running:
            return "Error: Elgato Stream Deck is not running on this computer."
        self.calls.append(tool)
        if tool == "generation_start":
            return json.dumps({"generation_id": "g"})
        assert arguments["generation_id"] == "g"
        if tool == "device_list":
            return json.dumps({"devices": [{"id": "deck", "name": "Deck"}]})
        if tool == "profile_list":
            return json.dumps({"profiles": [{"id": p["id"], "name": p["name"]} for p in self.profiles]})
        layers = self.profiles[0]["layers"]
        if tool == "profile_switch":
            for layer in layers:
                layer["is_visible"] = layer["id"] == arguments["layer_id"]
            return "{}"
        assert tool == "layer_list"
        return json.dumps({"layers": copy.deepcopy(layers)})

    @property
    def visible(self):
        return next(layer["name"] for layer in self.profiles[0]["layers"] if layer["is_visible"])


@pytest.fixture
def skill():
    skill = object.__new__(StreamDeckPages)
    skill._seen = skill._shown = ()
    skill._retry_at, skill._failing, skill._generation = 0.0, False, None
    names = {"ship": "Ship", "combat": "Combat", "mining": "Mining", "landing": ""}
    skill.retrieve_custom_property_value = lambda prop, errors: names[prop]
    skill.log = SimpleNamespace(lines=[], info=lambda text, server_only=False: skill.log.lines.append((text, server_only)))
    skill.now = player("ship")
    skill.deck = Deck()
    skill.wingman = SimpleNamespace(
        sc_telemetry=SimpleNamespace(situation=lambda: skill.now),
        tools=SimpleNamespace(call_server=skill.deck.call_server),
    )
    return skill


def ticks(skill, count=2, operator_mode="flight"):
    async def run():
        for _ in range(count):
            await skill._on_state({"player": {"operator_mode": operator_mode}})

    asyncio.run(run())


def test_the_deck_switches_once_and_leaves_the_user_alone_after_that(skill):
    skill.now = player("ship", "combat")
    ticks(skill, 5)
    assert skill.deck.visible == "Combat"
    assert skill.deck.calls.count("profile_switch") == 1
    assert skill.log.lines == [("Page: Combat", False)]

    # The user turns to another page in the same fight.
    for layer in skill.deck.profiles[0]["layers"]:
        layer["is_visible"] = layer["name"] == "Mining"
    ticks(skill, 5)
    assert skill.deck.visible == "Mining"

    skill.now = player("ship")
    ticks(skill)
    assert skill.deck.visible == "Ship"
    assert "action_execute" not in skill.deck.calls


def test_the_skill_names_the_server_it_works_through():
    """The client switches that server on with the skill."""
    with open(module.__file__.replace("main.py", "default_config.yaml"), encoding="utf-8") as file:
        manifest = SkillConfig(**yaml.safe_load(file))
    servers = [server["name"] for server in template("mcp.template.yaml")["servers"]]

    assert manifest.requires_mcp == [module.SERVER]
    assert module.SERVER in servers
    # Every page the skill looks for has a setting for its name.
    settings = {prop.id for prop in manifest.custom_properties}
    assert settings == {page for state in STATES for page in wanted_pages(*state)}


def test_a_state_that_only_passes_by_switches_nothing(skill):
    ticks(skill)
    ticks(skill, 1, "mining")
    ticks(skill, 1, "flight")

    assert "profile_switch" not in skill.deck.calls


def test_an_empty_name_falls_back_to_the_ship(skill):
    skill.deck.profiles[0]["layers"][0]["is_visible"] = False
    skill.deck.profiles[0]["layers"][2]["is_visible"] = True
    skill.now = player("ship", "landing")
    ticks(skill)

    assert skill.deck.visible == "Ship"


def test_a_closed_app_is_tried_again_and_noted_once(skill, monkeypatch):
    monkeypatch.setattr(module, "RETRY_SECONDS", 0.0)
    skill.deck.running = False
    skill.now = player("ship", "combat")
    ticks(skill, 6)
    assert len(skill.log.lines) == 1 and all(server_only for _text, server_only in skill.log.lines)

    skill.deck.running = True
    ticks(skill)
    assert skill.deck.visible == "Combat"
