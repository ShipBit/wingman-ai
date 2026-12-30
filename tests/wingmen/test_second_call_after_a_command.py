"""The command ran, and then the model fails, says nothing or is overtaken."""
from types import SimpleNamespace
import pytest
from services import command_executor
from tests.wingmen.conftest import execute

TAP = {"keyboard": {"hotkey": "n"}}


def key(k): return {"keyboard": {"hotkey": k}}
def pressed(t): return [w for k, w in t.events if k == "press"]


def second_call(turn, monkeypatch, what):
    """The first call answers, the second one does `what`."""
    ask = turn.ask
    async def asking(messages, tools=None, tool_choice="auto"):
        if turn.asked == 1:
            turn.asked += 1
            return what()
        return await ask(messages, tools, tool_choice)
    turn.wingman.llm = SimpleNamespace(ask=asking)


def test_the_provider_fails_after_the_command(turn, monkeypatch):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    def down(): raise RuntimeError("503")
    second_call(turn, monkeypatch, down)
    turn.run()
    assert pressed(turn) == ["n"] and turn.said == ["Gear is down."]


def test_the_provider_sends_no_choice_after_the_command(turn, monkeypatch):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    second_call(turn, monkeypatch, lambda: None)
    assert turn.run().said == ["Gear is down."]


def test_the_provider_fails_after_a_failed_command(turn, monkeypatch):
    turn.command("Gear", TAP)
    def broken(*a, **k): raise RuntimeError("no keyboard")
    monkeypatch.setattr(command_executor.keyboard, "press", broken)
    turn.model("Gear is down.", execute("Gear"))
    second_call(turn, monkeypatch, lambda: None)
    assert turn.run().said == []


def test_a_newer_turn_took_over(turn, monkeypatch):
    """The user already said something else: nothing of the old turn is said."""
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("Answer to the newer request.")
    turn.model("Gear is down, all good.")
    ask = turn.ask
    async def asking(messages, tools=None, tool_choice="auto"):
        if turn.asked == 1:
            await turn.wingman._llm_call()  # what the newer turn does
        return await ask(messages, tools, tool_choice)
    turn.wingman.llm = SimpleNamespace(ask=asking)
    assert turn.run().said == []


@pytest.mark.parametrize("blank", [" ", "\n", "\n\n"])
def test_a_blank_answer_is_no_answer(turn, blank):
    turn.command("Gear", TAP)
    turn.model("Gear is down.", execute("Gear"))
    turn.model(blank)
    assert turn.run().said == ["Gear is down."]


def test_a_long_command_in_the_second_round_is_not_silent(turn):
    turn.command("Doors", key("l"))
    turn.command("Landing", key("n"), {"wait": 9}, key("u"))
    turn.model("Doors first.", execute("Doors"))
    turn.model("Now we land.", execute("Landing"))
    turn.model("We are down.")
    seen = [e for e in turn.run().events if e[0] in ("said", "wait")]
    assert [e for e in seen if e[1] != "0.1"][0][0] == "said", seen


def test_no_empty_assistant_message_in_the_history(turn, monkeypatch):
    turn.command("Gear", TAP)
    def broken(*a, **k): raise RuntimeError("no keyboard")
    monkeypatch.setattr(command_executor.keyboard, "press", broken)
    turn.model("Gear is down.", execute("Gear"))
    turn.model("")
    turn.run()
    empty = [m for m in turn.wingman.conversation.messages if (m.get("role") if isinstance(m, dict) else m.role) == "assistant"
             and not (m.get("content") if isinstance(m, dict) else m.content) and not getattr(m, "tool_calls", None)]
    assert not empty, turn.history
