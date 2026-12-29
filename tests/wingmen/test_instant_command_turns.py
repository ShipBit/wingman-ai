"""A command started by its exact phrase has no model call before it. When it
breaks, the user hears that, and a long one is not silent until its end."""

from types import SimpleNamespace

import pytest

from services import command_executor

TAP = {"keyboard": {"hotkey": "n"}}
LANDING = ({"wait": 7}, {"keyboard": {"hotkey": "n", "hold": 5}}, {"wait": 7})


@pytest.fixture
def broken(monkeypatch):
    def breaks(*_args):
        raise RuntimeError("no keyboard")

    monkeypatch.setattr(command_executor.keyboard, "press", breaks)


def decided(turn, monkeypatch, name):
    """The decision model picks the command instead of the phrase."""
    async def pick(*_args):
        return name

    monkeypatch.setattr(type(turn.wingman.decision_gate), "active", True)
    monkeypatch.setattr(turn.wingman.decision_gate, "pick_command", pick)


@pytest.mark.parametrize("by_phrase", [True, False])
def test_a_command_that_breaks_is_told_and_nobody_confirms_it(turn, monkeypatch, broken, by_phrase):
    turn.command("Gear", TAP, instant_activation=["gear down"])
    if not by_phrase:
        decided(turn, monkeypatch, "Gear")
    turn.model("Gear is down.")  # what the model would say: it is only told to confirm
    turn.run("Gear down" if by_phrase else "Get the wheels out")
    assert turn.said == ["Gear: something went wrong."]
    assert turn.asked == 0
    assert turn.history[-1] == ("assistant", "Gear: something went wrong.")


def test_a_command_that_works_is_confirmed_as_before(turn):
    turn.command("Gear", TAP, instant_activation=["gear down"])
    turn.model("Gear is down.")
    turn.run("Gear down")
    assert turn.said == ["Gear is down."] and turn.tool_choices == ["none"]


def test_the_others_of_the_phrase_do_not_hide_the_broken_one(turn, broken):
    turn.command("Gear", TAP, instant_activation=["land"])
    turn.command("Lights", {"write": "l"}, instant_activation=["land"], responses=["Lights are on."])
    assert turn.run("Land").said == ["Gear: something went wrong. Lights are on."]


@pytest.mark.parametrize("by_phrase", [True, False])
def test_a_long_command_says_at_once_that_it_runs(turn, monkeypatch, by_phrase):
    turn.command("Landing Sequence", *LANDING, instant_activation=["landing sequence"])
    if not by_phrase:
        decided(turn, monkeypatch, "Landing Sequence")
    turn.model("We are down.")
    turn.run("Landing sequence" if by_phrase else "Take us down, the whole way")
    order = [what for what in turn.events if what[0] in ("said", "wait", "press")]
    # The support model that writes the waiting line is not there in a test.
    assert order[0] == ("said", "Landing Sequence.")
    assert order[-1] == ("said", "We are down.")


@pytest.mark.parametrize(
    "actions, config",
    [
        ([TAP], {}),
        (LANDING, {"confirm": True}),  # the player is asked first
        (LANDING, {"responses": ["."]}),  # meant to run without a word
    ],
)
def test_no_waiting_line_where_it_does_not_belong(turn, actions, config):
    turn.command("Landing", *actions, instant_activation=["landing"], **config)
    turn.model("Done.")
    turn.run("Landing")
    assert "Landing." not in turn.said


def test_long_instant_command_when_the_support_model_has_no_usable_line(turn, monkeypatch):
    turn.command("Landing", {"keyboard": {"hotkey": "n", "hold": 0.1}}, {"wait": 7}, {"keyboard": {"hotkey": "u"}}, instant_activation=["Landing sequence"])
    turn.wingman.settings.filler_responses = True
    ai = SimpleNamespace(is_ready=lambda: True, support=lambda *a, **k: SimpleNamespace(text="Well then, let me go and see about that landing now, Captain"))
    turn.wingman.filler._get_local_ai = lambda: ai
    def sleep(s):
        import time as t
        if s > 1:
            t.sleep(0.4)
            turn.events.append(("wait", s))
    monkeypatch.setattr(command_executor.time, "sleep", sleep)
    turn.model("We are down.")
    turn.run("Landing sequence")
    kinds = [e for e in turn.events if e[0] in ("said", "wait")]
    assert kinds[0][0] == "said", kinds
