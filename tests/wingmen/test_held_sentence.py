"""A sentence the model writes next to a command is said when it is true, and
not at all when the command did not run."""

import pytest

from services import command_executor
from services.command_executor import ActionRejected, seconds_until_last_input
from tests.wingmen.conftest import execute

TAP = {"keyboard": {"hotkey": "n"}}


def hold(seconds):
    return {"keyboard": {"hotkey": "n", "hold": seconds}}


def order(turn, *kinds):
    return [kind for kind, _ in turn.events if kind in kinds]


def test_the_sentence_comes_after_the_key_and_ends_the_turn(turn):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn.run()
    assert turn.said == ["Gear is down."] and turn.asked == 1
    assert order(turn, "press", "said") == ["press", "said"]
    # In the history as if the model had answered after the command.
    assert turn.history[-3:] == [("assistant", ""), ("tool", "OK"), ("assistant", "Gear is down.")]


def refused(*_args, **_kwargs):
    raise ActionRejected("Star Citizen refused gear", "FILTERED")


def broken(*_args, **_kwargs):
    raise RuntimeError("no keyboard")


@pytest.mark.parametrize("failure", [refused, broken])
def test_a_command_that_fails_is_told_by_the_model_and_the_sentence_never_said(turn, monkeypatch, failure):
    turn.command("Gear", TAP)
    monkeypatch.setattr(command_executor.keyboard, "press", failure)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("The game blocks that right now.")
    turn.run()
    assert turn.said == ["The game blocks that right now."]
    assert not any("Gear is down." in text for _, text in turn.history)


@pytest.mark.parametrize("call", [execute("Warp"), ("execute_command", '{"command_na')])
def test_a_command_that_is_none_is_a_failure(turn, call):
    turn.command("Gear", TAP)
    turn.model("Warp engaged.", call)
    turn.model("There is no warp drive on board.")
    assert turn.run().said == ["There is no warp drive on board."]


def test_one_sentence_for_two_commands_waits_for_both(turn):
    turn.command("Shields", {"keyboard": {"hotkey": "o"}})
    turn.command("Weapons", hold(2))
    turn.model("Shields up, weapons hot.", execute("Shields"), execute("Weapons"))
    turn.run()
    assert turn.said == ["Shields up, weapons hot."]
    assert order(turn, "press", "said") == ["press", "press", "said"]


@pytest.mark.parametrize("names", [("Shields", "Warp"), ("Warp", "Shields")])
def test_if_one_of_two_fails_the_sentence_about_both_is_not_said(turn, names):
    turn.command("Shields", {"keyboard": {"hotkey": "o"}})
    turn.model("Shields up, warp engaged.", *map(execute, names))
    turn.model("Shields are up, but we have no warp.")
    assert turn.run().said == ["Shields are up, but we have no warp."]


def test_a_failure_is_told_even_if_another_command_has_its_own_response(turn):
    turn.command("Shields", {"keyboard": {"hotkey": "o"}}, responses=["Shields up."])
    turn.model("All done.", execute("Warp"), execute("Shields"))
    turn.model("There is no warp drive.")
    assert turn.run().said == ["Shields up.", "There is no warp drive."]


def test_a_response_of_the_command_is_said_in_place_of_the_sentence(turn):
    turn.command("Shields", {"keyboard": {"hotkey": "o"}}, responses=["Shields up."])
    turn.model("They are up, Captain.", execute("Shields"))
    assert turn.run().said == ["Shields up."]


def test_a_key_that_stood_in_for_the_game_claims_no_state(turn, monkeypatch):
    """The game could not be asked, the key may have toggled the wrong way."""
    turn.command("Gear Down", {"sc_action": {"action_name": "v_deploy_landing_system"}, **TAP})
    turn.model("Gear is down.", execute("Gear Down"))
    turn.model("I switched the gear.")
    assert turn.run().said == ["I switched the gear."]


def test_a_held_key_is_not_waited_for(turn):
    turn.command("Quantum Jump", hold(2))
    turn.model("Jump drive engaged.", execute("Quantum Jump"))
    seen = turn.run().events
    assert seen.index(("said", "Jump drive engaged.")) < seen.index(("release", "n"))


def test_an_error_after_the_sentence_is_still_told(turn, monkeypatch):
    turn.command("Quantum Jump", hold(2))
    monkeypatch.setattr(command_executor.keyboard, "release", broken)
    turn.model("Jump drive engaged.", execute("Quantum Jump"))
    turn.model("Something went wrong with the drive.")
    assert turn.run().said == ["Jump drive engaged.", "Something went wrong with the drive."]


LANDING = (hold(0.1), {"wait": 7}, hold(5), {"wait": 7}, {"keyboard": {"hotkey": "u"}})


def test_a_long_sequence_says_what_runs_and_the_sentence_only_at_the_end(turn):
    turn.command("Landing Sequence", *LANDING)
    turn.model("We are down.", execute("Landing Sequence"))
    seen = [e for e in turn.run().events if e[0] in ("said", "press")]
    # The support model that writes the waiting line is not there in a test.
    assert seen[0] == ("said", "Landing Sequence.")
    assert seen[-2:] == [("press", "u"), ("said", "We are down.")]


@pytest.mark.parametrize(
    "actions, seconds",
    [
        ([TAP], 0),
        ([hold(2)], 0),
        (LANDING, 19.1),
        # A modifier held around a key: letting go of it is no input.
        ([{"keyboard": {"hotkey": "f4", "press": True, "release": False}}, {"wait": 1.5}, hold(4), {"wait": 1},
          {"keyboard": {"hotkey": "f4", "press": False, "release": True}}], 1.5),
        ([], 0),
    ],
)
def test_how_long_a_command_can_still_fail(turn, actions, seconds):
    turn.command("X", *actions)
    assert seconds_until_last_input(turn.wingman.get_command("X")) == pytest.approx(seconds)


def test_a_sentence_next_to_another_tool_is_as_before(turn):
    turn.command("Gear", TAP)
    turn.model("Let me see.", execute("Gear"), ("look_up", {}))
    turn.model("All good.")
    assert turn.run().said == ["All good."]
