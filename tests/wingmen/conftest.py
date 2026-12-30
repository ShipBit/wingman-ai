"""A whole turn of a real Wingman: the model is a script, the keyboard and the
voice only write down what reaches them."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from openai.types.chat import ChatCompletion

import services.command_executor as command_executor
import wingmen.wingman as wingman_module
from api.interface import CommandConfig, WingmanConfig
from services.audio_library import AudioLibrary
from services.audio_player import AudioPlayer
from wingmen.wingman import Wingman


class Turn:
    def __init__(self, wingman: Wingman):
        self.wingman = wingman
        self.events: list[tuple[str, str]] = []
        """What happened, in order: ("press", key), ("wait", seconds), ("said", text), …"""
        self.asked = 0
        """How often the model was called."""
        self.tool_choices: list[str] = []
        self._answers: list[ChatCompletion] = []

    @property
    def said(self) -> list[str]:
        return [what for kind, what in self.events if kind == "said"]

    @property
    def history(self) -> list[tuple[str, str]]:
        """Role and text of every message."""
        return [
            (m["role"], m.get("content") or "") if isinstance(m, dict) else (m.role, m.content or "")
            for m in self.wingman.conversation.messages
        ]

    def command(self, name: str, *actions: dict, **config) -> None:
        self.wingman.config.commands.append(CommandConfig(name=name, actions=list(actions), **config))

    def model(self, text: str = "", *calls: tuple[str, dict]) -> None:
        """The model's next answer."""
        message = {"role": "assistant", "content": text or None}
        if calls:
            message["tool_calls"] = [
                {"id": f"call_{len(self._answers)}_{i}", "type": "function",
                 "function": {"name": name, "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments)}}
                for i, (name, arguments) in enumerate(calls)
            ]
        self._answers.append(ChatCompletion.model_validate({
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        }))

    async def ask(self, messages, tools=None, tool_choice="auto"):
        self.asked += 1
        self.tool_choices.append(tool_choice)
        self.events.append(("model", ""))
        return self._answers.pop(0)

    def run(self, text: str = "Do it, please") -> "Turn":
        asyncio.run(self.wingman.process(text))
        return self


def execute(name: str, **more) -> tuple[str, dict]:
    return "execute_command", {"command_name": name, **more}


@pytest.fixture
def turn(boot_config_manager, monkeypatch) -> Turn:
    monkeypatch.setattr(wingman_module, "SecretKeeper", lambda: SimpleNamespace(
        secrets={}, secret_events=SimpleNamespace(subscribe=lambda *_: None)))
    manager = boot_config_manager()
    config = manager.load_defaults_config()
    values = manager.convert_to_dict(config)
    values.update(name="Computer", commands=[], skills=[], record_bindings=[], prompts={**values["prompts"], "backstory": "A ship's computer."})
    settings = manager.settings_config
    player = AudioPlayer(None, None, None)
    wingman = Wingman("Computer", WingmanConfig(**values), settings, player, AudioLibrary())
    wingman.config.persistent_memory = False
    wingman.config.hud.chat = wingman.config.hud.info = False
    result = Turn(wingman)
    wingman.llm = result

    async def play_to_user(text, no_interrupt=False, *_args, **_kwargs):
        result.events.append(("said", text))
        return True

    monkeypatch.setattr(wingman, "play_to_user", play_to_user)
    # Speech gets a thread of its own; here it is written down in order.
    monkeypatch.setattr(wingman, "threaded_execution", lambda _function, text, *_: result.events.append(("said", text)))
    keys = command_executor.keyboard
    for name in ("press", "release", "send", "direct_event", "write"):
        monkeypatch.setattr(keys, name, lambda key, *_a, _n=name, **_k: result.events.append((_n, str(key))))
    monkeypatch.setattr(command_executor, "time", SimpleNamespace(
        sleep=lambda seconds: result.events.append(("wait", f"{seconds:g}"))))
    return result
