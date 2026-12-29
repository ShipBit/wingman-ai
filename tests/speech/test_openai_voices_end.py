"""OpenAI switches off its voices on January 6, 2027. A Wingman set to one says so, on screen and with a beep."""

import asyncio
from datetime import date
from types import SimpleNamespace

import httpx
import openai
import pytest

import providers.open_ai as open_ai_module
import wingmen.wingman as wingman_module
from api.enums import ToastType
from providers.open_ai import NotOfferedError, OpenAi
from services.speech_priority import SpeechPriority
from services.voice_service import VoiceService
from wingmen.wingman import Wingman

BEFORE, AFTER = date(2027, 1, 5), date(2027, 1, 6)
GONE = {"message": "The model `tts-1` has been deprecated.", "type": "invalid_request_error", "code": "model_not_found"}


def speak(monkeypatch, status, error, today, model="tts-1", stream=False):
    toasts = []
    monkeypatch.setattr(open_ai_module.printr, "toast_error", toasts.append)
    monkeypatch.setattr(open_ai_module, "date", SimpleNamespace(today=lambda: today))
    provider = OpenAi(api_key="key")
    provider.client = openai.OpenAI(
        api_key="key", max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, json={"error": error}))),
    )
    asyncio.run(provider.play_audio("Hi", "nova", model, 1.0, None, None, "Computer", stream))
    return toasts


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("today", [BEFORE, AFTER])
def test_a_voice_model_openai_no_longer_has(monkeypatch, today, stream):
    with pytest.raises(NotOfferedError):
        speak(monkeypatch, 404, GONE, today, stream=stream)


def test_from_that_day_on_the_wording_does_not_matter(monkeypatch):
    with pytest.raises(NotOfferedError):
        speak(monkeypatch, 400, {"message": "Unsupported.", "type": "bad"}, AFTER)


@pytest.mark.parametrize("status, today", [(400, BEFORE), (401, AFTER), (429, AFTER), (500, AFTER)])
def test_any_other_refusal_is_shown_as_it_is(monkeypatch, status, today):
    assert any("Nope" in toast for toast in speak(monkeypatch, status, {"message": "Nope", "type": "bad"}, today))


@pytest.fixture
def said_and_heard(monkeypatch):
    shown, beeps = [], []

    async def print_async(text, **more):
        shown.append((text, more.get("toast")))

    monkeypatch.setattr(wingman_module.printr, "print_async", print_async)
    return shown, beeps


def play(beeps, priority=SpeechPriority.ANSWER, volume=0.8):
    async def play_audio(**_):
        raise NotOfferedError("tts-1")

    wingman = SimpleNamespace(
        name="Computer", _unloaded=False, skills=[], tts=SimpleNamespace(play_audio=play_audio),
        config=SimpleNamespace(
            sound=SimpleNamespace(volume=volume), features=SimpleNamespace(tts_provider="openai")),
        settings=SimpleNamespace(spoken_language="en", pronunciation=SimpleNamespace(rules=[], presets=[])),
        audio_player=SimpleNamespace(play_wav_sample=lambda file, volume: beeps.append((file, volume)), is_playing=False),
    )

    async def wait_for_turn(*_):
        return True

    wingman._wait_for_turn = wait_for_turn
    wingman._tell_not_offered = lambda message: Wingman._tell_not_offered(wingman, message)
    return asyncio.run(Wingman.play_to_user(wingman, "Hello", priority=priority))


def test_an_answer_that_cannot_be_spoken_is_shown_and_beeps(said_and_heard):
    shown, beeps = said_and_heard
    assert play(beeps) is False
    [(text, toast)] = shown
    assert "OpenAI has switched off its voices" in text and "Computer" in text and toast == ToastType.ERROR
    assert beeps == [("beep.wav", 0.8)]


def test_a_line_in_the_background_does_not_add_a_second_message(said_and_heard):
    shown, beeps = said_and_heard
    assert play(beeps, SpeechPriority.BACKGROUND) is False
    assert (shown, beeps) == ([], [])


def test_trying_out_the_voice_in_the_settings_says_so_too():
    async def gone(playback):
        playback.close()
        raise NotOfferedError("tts-1")

    toasts = []
    service = SimpleNamespace(
        _run_playback=gone, _spoken=lambda text, *_: text, audio_player=None,
        printr=SimpleNamespace(toast_error=toasts.append),
    )
    asyncio.run(VoiceService.play_openai_tts(service, "Hi", "key", "nova", "tts-1", 1.0, None, False))
    assert "switched off" in toasts[0]
