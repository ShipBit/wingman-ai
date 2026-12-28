"""The model says what it is about to look up, next to the tool call."""

import pytest

from services.filler_response import MIN_REST_S
from tests.wingmen.conftest import execute

LOOKUP = ("price_lookup", {"item": "quantanium"})


def seen(turn):
    return [event for event in turn.events if event[0] in ("model", "said")]


def test_the_line_is_said_before_the_tool_and_the_answer_after_it(turn):
    turn.model("Let me check the market.", LOOKUP)
    turn.model("Lorville pays best.")
    turn.run("Where do I sell quantanium?")
    assert seen(turn) == [("model", ""), ("said", "Let me check the market."), ("model", ""), ("said", "Lorville pays best.")]


@pytest.mark.parametrize(
    "line",
    [
        "Quantanium sells for 24000 at Lorville.",  # a result it cannot have
        "Shall I check the market?",
        "Let me have a very long look at every single market in this system.",
        "",
    ],
)
def test_a_line_that_claims_asks_or_rambles_is_not_said(turn, line):
    turn.model(line, LOOKUP)
    turn.model("Lorville pays best.")
    assert turn.run("Where do I sell quantanium?").said == ["Lorville pays best."]


def test_a_number_the_user_said_is_no_result(turn):
    turn.model("Checking routes for 96 units.", LOOKUP)
    turn.model("Lorville pays best.")
    assert turn.run("Sell 96 units").said[0] == "Checking routes for 96 units."


def test_one_line_per_turn(turn):
    turn.model("Opening the trade terminal.", ("activate_capability", {"capability_name": "uexcorp"}))
    turn.model("Now checking the prices.", LOOKUP)
    turn.model("Lorville pays best.")
    assert turn.run().said == ["Opening the trade terminal.", "Lorville pays best."]


@pytest.mark.parametrize(
    "calls",
    [
        [("memory_remember", {"text": "The user is called Kim"})],
        [execute("Gear"), LOOKUP],
    ],
)
def test_what_stands_next_to_storing_or_a_command_is_no_announcement(turn, calls):
    turn.command("Gear", {"keyboard": {"hotkey": "n"}})
    turn.model("Nice to meet you, Kim.", *calls)
    turn.model("Nice to meet you, Kim.")
    assert turn.run().said == ["Nice to meet you, Kim."]


def test_a_tool_that_is_always_fast_needs_no_line(turn):
    """The line would only hold back the answer."""
    for _ in range(3):
        turn.model("Let me check the market.", LOOKUP)
        turn.model("Lorville pays best.")
        turn.events.clear()
        turn.run()
    assert turn.said == ["Lorville pays best."]


def test_a_slow_tool_keeps_its_line(turn):
    for _ in range(3):
        turn.wingman.filler._rest.setdefault("price_lookup", type(turn.wingman.filler._latency)()).add(MIN_REST_S * 2)
    turn.model("Let me check the market.", LOOKUP)
    turn.model("Lorville pays best.")
    assert turn.run().said == ["Let me check the market.", "Lorville pays best."]


def test_switched_off(turn, monkeypatch):
    monkeypatch.setattr(turn.wingman.settings, "filler_responses", False)
    turn.model("Let me check the market.", LOOKUP)
    turn.model("Lorville pays best.")
    turn.run()
    assert turn.said == ["Lorville pays best."]
    assert "BEFORE A LOOKUP" not in turn.wingman.get_last_context()


def test_the_model_is_told_about_it(turn):
    turn.model("Hello.")
    turn.run()
    assert "BEFORE A LOOKUP" in turn.wingman.get_last_context()


@pytest.mark.parametrize("line", ["Playing your music.", "Timer is set."])
def test_an_acting_skill_is_not_confirmed_twice(turn, line):
    turn.model(line, ("spotify_play", {}))
    turn.model(line)
    assert turn.run("Do it").said == [line]
