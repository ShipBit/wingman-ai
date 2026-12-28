"""A sentence the model writes next to a command was written before anything
happened. It neither is spoken nor ends the turn: the model answers once it has
seen what its commands did, and may send the next one instead."""

import threading
from types import SimpleNamespace

import pytest

from services import command_executor
from services.command_executor import ActionRejected, duration
from tests.wingmen.conftest import execute
from wingmen.wingman import MAX_COMMAND_ROUNDS

TAP = {"keyboard": {"hotkey": "n"}}


def key(name):
    return {"keyboard": {"hotkey": name}}


def hold(seconds):
    return {"keyboard": {"hotkey": "n", "hold": seconds}}


def order(turn, *kinds):
    return [kind for kind, _ in turn.events if kind in kinds]


def pressed(turn):
    return [what for kind, what in turn.events if kind == "press"]


def refused(*_args, **_kwargs):
    raise ActionRejected("Star Citizen refused gear", "FILTERED")


def broken(*_args, **_kwargs):
    raise RuntimeError("no keyboard")


def test_the_second_command_still_comes(turn):
    turn.command("Ramp Up", key("r"))
    turn.command("Doors Lock", key("l"))
    turn.model("Ramp's coming up, Skipper.", execute("Ramp Up"))
    turn.model("And the doors.", execute("Doors Lock"))
    turn.model("Ramp is up and the doors are locked.")
    turn.run()
    assert pressed(turn) == ["r", "l"]
    assert turn.said == ["Ramp is up and the doors are locked."]


def test_one_command_is_confirmed_once_and_after_the_key(turn):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("The gear is out.")
    turn.run()
    assert turn.said == ["The gear is out."] and turn.asked == 2
    assert order(turn, "press", "model", "said") == ["model", "press", "model", "said"]
    # The model sees its call and the result, not a sentence it never said.
    assert turn.history[-3:] == [("assistant", ""), ("tool", "OK"), ("assistant", "The gear is out.")]


def test_a_command_without_a_sentence_takes_no_more_calls_than_before(turn):
    turn.command("Gear", TAP)
    turn.model("", execute("Gear"))
    turn.model("The gear is out.")
    turn.run()
    assert turn.said == ["The gear is out."] and turn.asked == 2


def test_a_claim_made_before_the_result_is_never_heard(turn):
    turn.command("Request Landing", TAP)
    turn.model("You are cleared to land.", execute("Request Landing"))
    turn.model("The request is out, stand by.")
    turn.run()
    assert turn.said == ["The request is out, stand by."]
    assert not any("cleared" in text for _, text in turn.history)


def test_the_sentence_is_said_if_the_model_has_nothing_to_add(turn):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("")
    turn.run()
    assert turn.said == ["Gear is down."]
    assert turn.history[-1] == ("assistant", "Gear is down.")


@pytest.mark.parametrize("failure", [refused, broken])
def test_but_not_if_the_command_failed(turn, monkeypatch, failure):
    turn.command("Gear", TAP)
    monkeypatch.setattr(command_executor.keyboard, "press", failure)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("")
    assert turn.run().said == []


def test_nor_if_a_key_stood_in_for_the_game(turn):
    """The game could not be asked, the key may have toggled the wrong way."""
    turn.command("Gear Down", {"sc_action": {"action_name": "v_deploy_landing_system"}, **TAP})
    turn.model("Gear is down.", execute("Gear Down"))
    turn.model("")
    assert turn.run().said == []


def test_nor_an_older_sentence_than_the_last_command(turn):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("", execute("Gear"))
    turn.model("")
    assert turn.run().said == []


@pytest.mark.parametrize("failure", [refused, broken])
def test_a_failure_is_told_by_the_model(turn, monkeypatch, failure):
    turn.command("Gear", TAP)
    monkeypatch.setattr(command_executor.keyboard, "press", failure)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("The game blocks that right now.")
    assert turn.run().said == ["The game blocks that right now."]


@pytest.mark.parametrize("call", [execute("Warp"), ("execute_command", '{"command_na')])
def test_a_command_that_is_none_is_a_failure(turn, call):
    turn.command("Gear", TAP)
    turn.model("Warp engaged.", call)
    turn.model("")
    assert turn.run().said == []


def test_a_failure_is_told_even_if_another_command_has_its_own_response(turn):
    turn.command("Shields", key("o"), responses=["Shields up."])
    turn.model("All done.", execute("Warp"), execute("Shields"))
    turn.model("There is no warp drive.")
    assert turn.run().said == ["Shields up.", "There is no warp drive."]


def test_a_response_of_the_command_still_ends_the_turn_at_once(turn):
    turn.command("Shields", key("o"), responses=["Shields up."])
    turn.model("They are up, Captain.", execute("Shields"))
    turn.run()
    assert turn.said == ["Shields up."] and turn.asked == 1


@pytest.mark.parametrize("sentence", ["Lights on, shields up.", ""])
@pytest.mark.parametrize("words", [".", "Lights on."])
@pytest.mark.parametrize("names", [("Lights", "Shields"), ("Shields", "Lights")])
def test_a_response_speaks_only_for_its_own_command(turn, names, words, sentence):
    turn.command("Lights", key("l"), responses=[words])
    turn.command("Shields", key("o"))
    turn.model(sentence, *map(execute, names))
    turn.model("Shields are up.")
    turn.run()
    assert sorted(pressed(turn)) == ["l", "o"]
    assert [text for text in turn.said if text != "."] == [w for w in (words, "Shields are up.") if w != "."]


def test_two_commands_with_responses_need_no_model(turn):
    turn.command("Lights", key("l"), responses=["Lights on."])
    turn.command("Shields", key("o"), responses=["Shields up."])
    turn.model("Both done.", execute("Lights"), execute("Shields"))
    turn.run()
    assert turn.said == ["Lights on.", "Shields up."] and turn.asked == 1


@pytest.mark.parametrize("ident", ["", None])
def test_calls_without_an_id_run_once(turn, ident):
    """Some servers send none."""
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn._answers[0].choices[0].message.tool_calls[0].id = ident
    turn.model("The gear is out.")
    turn.run()
    assert pressed(turn) == ["n"] and turn.said == ["The gear is out."]


def test_a_model_that_never_stops_is_stopped(turn):
    turn.command("Gear", TAP)
    for _ in range(MAX_COMMAND_ROUNDS + 1):
        turn.model("One moment.", execute("Gear"))
    turn.run()
    assert len(pressed(turn)) == MAX_COMMAND_ROUNDS
    assert turn.tool_choices == ["auto"] * MAX_COMMAND_ROUNDS + ["none"]
    assert turn.said == ["One moment."]


LANDING = (hold(0.1), {"wait": 7}, hold(5), {"wait": 7}, key("u"))


def test_a_long_sequence_says_what_runs_and_is_confirmed_at_the_end(turn):
    turn.command("Landing Sequence", *LANDING)
    turn.model("We are down.", execute("Landing Sequence"))
    turn.model("We have landed.")
    seen = [e for e in turn.run().events if e[0] in ("said", "press")]
    # The support model that writes the waiting line is not there in a test.
    assert seen[0] == ("said", "Landing Sequence.")
    assert seen[-2:] == [("press", "u"), ("said", "We have landed.")]


@pytest.mark.parametrize("line", ["Well then, let me go and see about that landing now, Captain", None])
def test_a_long_sequence_is_not_silent_when_the_support_model_has_no_line(turn, monkeypatch, line):
    def support(*_args, **_kwargs):
        if not line:
            raise RuntimeError("the support model is gone")
        return SimpleNamespace(text=line)

    spoken = threading.Event()
    speak = turn.wingman._speak_filler

    def speak_filler(text):
        speak(text)
        spoken.set()

    def sleep(seconds):
        if seconds > 1:
            spoken.wait(5)
            turn.events.append(("wait", f"{seconds:g}"))

    turn.wingman.settings.filler_responses = True
    monkeypatch.setattr(turn.wingman.filler, "_get_local_ai", lambda: SimpleNamespace(is_ready=lambda: True, support=support))
    monkeypatch.setattr(turn.wingman.filler, "_speak", speak_filler)
    monkeypatch.setattr(command_executor.time, "sleep", sleep)
    turn.command("Landing Sequence", *LANDING)
    turn.model("", execute("Landing Sequence"))
    turn.model("We have landed.")
    seen = [e for e in turn.run().events if e[0] in ("said", "wait")]
    assert seen[0] == ("said", "Landing Sequence.") and seen[-1] == ("said", "We have landed.")


@pytest.mark.parametrize("actions, seconds", [([TAP], 0.1), ([hold(2)], 2), (LANDING, 19.2), ([], 0)])
def test_how_long_a_command_takes(turn, actions, seconds):
    turn.command("X", *actions)
    assert duration(turn.wingman.get_command("X")) == pytest.approx(seconds)


def test_an_instant_command_is_confirmed_as_before(turn):
    turn.command("Gear", TAP, instant_activation=["gear down"])
    turn.model("Gear is down.")
    turn.run("Gear down!")
    assert pressed(turn) == ["n"] and turn.said == ["Gear is down."]
    assert turn.tool_choices == ["none"]


def test_a_sentence_next_to_another_tool_is_as_before(turn):
    turn.command("Gear", TAP)
    turn.model("Let me see.", execute("Gear"), ("look_up", {}))
    turn.model("All good.")
    assert turn.run().said == ["All good."]
