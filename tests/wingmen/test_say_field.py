"""A command call brings its confirmation along, in the ``say`` field."""

import pytest

from services import command_executor
from services.command_executor import ActionRejected
from tests.wingmen.conftest import execute

TAP = {"keyboard": {"hotkey": "n"}}


def test_the_model_is_offered_the_field_and_asked_to_fill_it(turn):
    turn.command("Gear", TAP)
    parameters = turn.wingman.build_tools()[0]["function"]["parameters"]
    assert list(parameters["properties"]) == ["command_name", "say"]
    assert parameters["required"] == ["command_name", "say"]


def test_it_is_said_after_the_key_and_needs_no_second_call(turn):
    turn.command("Gear", TAP)
    turn.model("", execute("Gear", say="Gear is down, Captain."))
    turn.run()
    assert [e for e in turn.events if e[0] in ("press", "said", "model")] == [
        ("model", ""), ("press", "n"), ("said", "Gear is down, Captain."),
    ]
    assert turn.history[-1] == ("assistant", "Gear is down, Captain.")


def test_it_is_not_said_when_the_command_fails(turn, monkeypatch):
    def refused(*_args):
        raise ActionRejected("refused", "FILTERED")

    turn.command("Gear", TAP)
    monkeypatch.setattr(command_executor.keyboard, "press", refused)
    turn.model("", execute("Gear", say="Gear is down."))
    turn.model("The game blocks that.")
    assert turn.run().said == ["The game blocks that."]


@pytest.mark.parametrize("say", [None, "", "  "])
def test_a_model_that_leaves_it_out_is_asked_as_before(turn, say):
    turn.command("Gear", TAP)
    turn.model("", execute("Gear", **({} if say is None else {"say": say})))
    turn.model("Gear is down.")
    assert turn.run().said == ["Gear is down."] and turn.asked == 2


def test_a_sentence_next_to_the_call_stands_in_for_it(turn):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    assert turn.run().said == ["Gear is down."] and turn.asked == 1


def test_with_both_only_the_field_is_said(turn):
    turn.command("Gear", TAP)
    turn.model("Lowering the gear.", execute("Gear", say="Gear is down."))
    assert turn.run().said == ["Gear is down."]


@pytest.mark.parametrize(
    "first, second, said",
    [
        ("Shields up.", "Weapons hot.", "Shields up. Weapons hot."),
        ("Ready to fight.", "Ready to fight.", "Ready to fight."),
        ("Shields up, weapons hot.", "", "Shields up, weapons hot."),
    ],
)
def test_two_commands_are_confirmed_in_one_go(turn, first, second, said):
    turn.command("Shields", {"keyboard": {"hotkey": "o"}})
    turn.command("Weapons", {"keyboard": {"hotkey": "g"}})
    turn.model("", execute("Shields", say=first), execute("Weapons", say=second))
    assert turn.run().said == [said]


def test_a_command_that_reports_something_is_told_by_the_model(turn):
    turn.command("Decoys", TAP, additional_context="Decoy count is now three")
    turn.model("", execute("Decoys", say="Done."))
    turn.model("Three decoys per launch now.")
    turn.run()
    assert turn.said == ["Three decoys per launch now."]
    assert ("tool", "Decoy count is now three") in turn.history


def test_a_command_with_a_response_and_a_report_says_its_response(turn):
    turn.command("Decoys", TAP, additional_context="Decoy count is now three", responses=["Three decoys."])
    turn.model("", execute("Decoys", say="Done."))
    assert turn.run().said == ["Three decoys."] and turn.asked == 1


def test_next_to_another_tool_the_model_answers_as_before(turn):
    turn.command("Gear", TAP)
    turn.model("", execute("Gear", say="Gear is down."), ("look_up", {}))
    turn.model("Gear is down, and the price is ten.")
    assert turn.run().said == ["Gear is down, and the price is ten."]


@pytest.mark.parametrize("arguments", [{"say": "Gear is down."}, {"command_name": "Gear", "say": "Gear is down."}])
def test_a_model_that_calls_the_command_by_its_name_keeps_its_sentence(turn, arguments):
    """Mistral does that."""
    turn.command("Gear", TAP)
    turn.model("", ("Gear", arguments))
    assert turn.run().said == ["Gear is down."]


def test_switched_off_everything_is_as_without_it(turn, monkeypatch):
    monkeypatch.setenv("WINGMAN_OFF", "say")
    turn.command("Gear", TAP)
    assert list(turn.wingman.build_tools()[0]["function"]["parameters"]["properties"]) == ["command_name"]
    turn.model("", execute("Gear", say="Gear is down."))
    turn.model("It is down.")
    assert turn.run().said == ["It is down."]
