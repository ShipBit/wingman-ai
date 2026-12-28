"""Edges of a sentence that waits for its commands: nothing runs twice, nobody is left without a word."""
from types import SimpleNamespace
import pytest
from openai.types.chat import ChatCompletion
from services import command_executor
from tests.wingmen.conftest import execute

TAP = {"keyboard": {"hotkey": "n"}}


class Endless(BaseException):
    pass


@pytest.mark.parametrize("ident", ["", None])
def test_a_tool_call_without_an_id_runs_once(turn, ident):
    """Gemini's OpenAI endpoint and some local servers send none."""
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn._answers[0].choices[0].message.tool_calls[0].id = ident
    turn.model("Gear is down.")
    presses = []

    def press(key, *_a, **_k):
        presses.append(key)
        if len(presses) > 5:
            raise Endless()

    command_executor.keyboard.press = press
    try:
        turn.run()
    except Endless:
        pass
    assert len(presses) == 1, f"pressed {len(presses)} times and still going"
    assert turn.said == ["Gear is down."]


@pytest.mark.parametrize("silent_first", [True, False])
def test_a_silent_command_does_not_swallow_the_confirmation_of_another(turn, silent_first):
    turn.command("Lights", {"keyboard": {"hotkey": "l"}}, responses=["."])
    turn.command("Shields", {"keyboard": {"hotkey": "o"}})
    names = ["Lights", "Shields"] if silent_first else ["Shields", "Lights"]
    turn.model("Lights on, shields up.", *map(execute, names))
    turn.model("Lights on, shields up.")
    turn.run()
    assert "Lights on, shields up." in turn.said, turn.said


def test_two_commands_one_with_a_response(turn):
    turn.command("Lights", {"keyboard": {"hotkey": "l"}}, responses=["Lights on."])
    turn.command("Shields", {"keyboard": {"hotkey": "o"}})
    turn.model("Lights on, shields up.", execute("Lights"), execute("Shields"))
    turn.model("Lights on, shields up.")
    turn.run()
    assert any("shields" in s.lower() for s in turn.said), turn.said



def test_long_command_when_the_support_model_has_no_usable_line(turn, monkeypatch):
    """Ready, but its line is too long, a question, or the call fails."""
    turn.command("Landing", {"keyboard": {"hotkey": "n", "hold": 0.1}}, {"wait": 7}, {"keyboard": {"hotkey": "u"}})
    turn.wingman.settings.filler_responses = True
    ai = SimpleNamespace(is_ready=lambda: True, support=lambda *a, **k: SimpleNamespace(text="Well then, let me go and see about that landing now, Captain"))
    turn.wingman.filler._get_local_ai = lambda: ai
    real = command_executor.time.sleep
    def sleep(s):
        import time as t
        if s > 1:
            t.sleep(0.4)
            turn.events.append(("wait", s))
    monkeypatch.setattr(command_executor.time, "sleep", sleep)
    turn.model("We are down.", execute("Landing"))
    turn.model("We are down.")
    turn.run()
    kinds = [e for e in turn.events if e[0] in ("said", "wait")]
    assert kinds[0][0] == "said", kinds


def test_the_key_is_let_go_when_speaking_breaks(turn, monkeypatch):
    turn.command("Quantum", {"keyboard": {"hotkey": "b", "hold": 2}})
    turn.model("Engaged.", execute("Quantum"))
    turn.model("Engaged.")
    def boom(*_a, **_k):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(turn.wingman, "threaded_execution", boom)
    turn.run()
    pressed = [e for e in turn.events if e == ("press", "b")]
    released = [e for e in turn.events if e == ("release", "b")]
    assert len(pressed) == len(released), turn.events
