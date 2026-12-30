"""A Wingman whose AI model was switched off cannot answer. It says why and where to change it."""

import asyncio
from types import SimpleNamespace

import pytest

import wingmen.wingman as wingman_module
from api.enums import ToastType
from providers.open_ai import NotOfferedError
from wingmen.wingman import Wingman


@pytest.mark.parametrize(
    "provider, name", [("openai", "OpenAI"), ("openrouter", "OpenRouter"), ("local_llm", "The AI server")]
)
@pytest.mark.parametrize("volume, beeps", [(1.0, ["beep.wav"]), (0.0, [])])
def test_the_user_is_told_which_model_and_where(monkeypatch, provider, name, volume, beeps):
    shown, played = [], []

    async def print_async(text, **more):
        shown.append((text, more["toast"]))

    async def ask(**_):
        raise NotOfferedError("gpt-4o")

    monkeypatch.setattr(wingman_module.printr, "print_async", print_async)
    wingman = SimpleNamespace(
        name="Computer", llm=SimpleNamespace(ask=ask),
        config=SimpleNamespace(
            features=SimpleNamespace(conversation_provider=SimpleNamespace(value=provider)),
            sound=SimpleNamespace(volume=volume)),
        audio_player=SimpleNamespace(play_wav_sample=lambda file, _volume: played.append(file)),
    )
    wingman._tell_not_offered = lambda message: Wingman._tell_not_offered(wingman, message)

    assert asyncio.run(Wingman.actual_llm_call(wingman, [])) is None
    assert shown == [(
        f"{name} does not offer the AI model 'gpt-4o'. Please select another AI model in the settings of Computer.",
        ToastType.ERROR,
    )]
    assert played == beeps
