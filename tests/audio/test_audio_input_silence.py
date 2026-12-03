"""A microphone stream that runs but delivers only exact zeros is dead (on
Windows, an MME stream whose device went away under it). It is reopened, by
a watchdog that waits longer after each reopen that brings no sound, and at
once when a push-to-talk clip came back silent."""

import numpy as np

from services.audio import input as audio_input
from services.audio.input import SILENCE_SECONDS, SILENCE_SECONDS_MAX, AudioInput

ZEROS = np.zeros(512, dtype=np.float32)
NOISE = np.full(512, 0.001, dtype=np.float32)


def make(monkeypatch):
    mic = AudioInput(on_frame=lambda frame: None)
    restarts = []
    monkeypatch.setattr(mic, "restart", lambda: restarts.append(True))
    monkeypatch.setattr(
        audio_input.threading,
        "Thread",
        lambda target, **kw: type("T", (), {"start": lambda self: target()})(),
    )
    return mic, restarts


def silent_for(mic, seconds):
    mic._zeros_s = seconds


def test_long_digital_silence_reopens_the_stream(monkeypatch):
    mic, restarts = make(monkeypatch)
    silent_for(mic, SILENCE_SECONDS + 1)
    mic._on_block(ZEROS)
    assert restarts == [True]


def test_a_quiet_but_live_microphone_is_left_alone(monkeypatch):
    mic, restarts = make(monkeypatch)
    silent_for(mic, SILENCE_SECONDS + 1)
    mic._on_block(NOISE)
    mic._on_block(ZEROS)
    assert restarts == []


def test_each_reopen_without_sound_waits_longer_up_to_a_limit(monkeypatch):
    mic, restarts = make(monkeypatch)
    waits = []
    for _ in range(8):
        waits.append(mic._silence_seconds)
        silent_for(mic, mic._silence_seconds + 1)
        mic._on_block(ZEROS)
    assert len(restarts) == 8
    assert waits[:2] == [SILENCE_SECONDS, SILENCE_SECONDS * 2]
    assert waits[-1] == SILENCE_SECONDS_MAX
    mic._on_block(NOISE)
    assert mic._silence_seconds == SILENCE_SECONDS


def test_silence_while_the_speakers_play_is_left_alone(monkeypatch):
    mic, restarts = make(monkeypatch)
    mic._output_busy = True
    silent_for(mic, SILENCE_SECONDS + 1)
    mic._on_block(ZEROS)
    assert restarts == []


def test_a_silent_push_to_talk_clip_reopens_at_once(monkeypatch):
    mic, restarts = make(monkeypatch)
    silent_for(mic, 5)
    assert mic.reopen_if_silent() is True
    assert restarts == [True]


def test_a_clip_from_a_microphone_that_had_sound_does_not_reopen(monkeypatch):
    mic, restarts = make(monkeypatch)
    mic._on_block(NOISE)
    assert mic.reopen_if_silent() is False
    assert restarts == []


def test_a_microphone_that_delivered_nothing_is_not_silent(monkeypatch):
    """On a duplex device the microphone stops while the speakers play. No
    blocks is not digital silence; a tap right after must not reopen it."""
    mic, restarts = make(monkeypatch)
    mic._on_block(NOISE)
    assert mic.reopen_if_silent() is False
    assert restarts == []


def test_a_silent_clip_during_playback_does_not_reopen(monkeypatch):
    mic, restarts = make(monkeypatch)
    silent_for(mic, 5)
    mic._output_busy = True
    assert mic.reopen_if_silent() is False
    assert restarts == []


def test_zeros_count_by_the_audio_delivered(monkeypatch):
    mic, restarts = make(monkeypatch)
    mic.device_rate = 16000
    for _ in range(int(SILENCE_SECONDS * 16000 / len(ZEROS)) + 1):
        mic._on_block(ZEROS)
    assert restarts == [True]
