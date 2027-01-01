"""A stop that comes while the speakers are still being opened. There is no stream yet that it could end, so it was
lost, and the answer the user had cancelled was spoken to its end."""

import asyncio
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from providers import elevenlabs as elevenlabs_module
from providers.elevenlabs import ElevenLabs
from services import audio_player as audio_player_module
from services.audio_player import AudioPlayer

CONFIG = SimpleNamespace(effects=[], play_beep=False, play_beep_apollo=False, volume=1.0)


class FakeStream:
    def __init__(self, finished_callback=None, callback=None, **_):
        self.calls = []
        self.finished_callback = finished_callback
        self.callback = callback

    @property
    def closed(self):
        return "close" in self.calls

    def start(self):
        self.calls.append("start")
        if self.finished_callback:
            threading.Thread(target=self.finished_callback).start()
        elif self.callback:
            threading.Thread(target=self._take_audio, daemon=True).start()

    def _take_audio(self):
        while not self.closed:
            self.callback(bytearray(64), 32, None, None)
            time.sleep(0.005)

    def stop(self):
        self.calls.append("stop")

    def close(self):
        self.calls.append("close")

    def write(self, _chunk):
        self.calls.append("write")


@pytest.fixture
def speakers(monkeypatch):
    """Opening them runs `while_opening` first, on a thread of its own, like a key on Core's loop."""
    state = SimpleNamespace(streams=[], while_opening=None)

    def open_stream(**kwargs):
        if state.while_opening:
            thread = threading.Thread(target=state.while_opening)
            thread.start()
            thread.join(5)
        state.streams.append(FakeStream(**kwargs))
        return state.streams[-1]

    for module, name in (
        (audio_player_module, "OutputStream"), (audio_player_module, "RawOutputStream"), (elevenlabs_module, "RawOutputStream"),
    ):
        monkeypatch.setattr(module.sd, name, open_stream)
    monkeypatch.setattr(AudioPlayer, "output_rate", staticmethod(lambda rate: rate))
    monkeypatch.setattr(AudioPlayer, "_save_generated_audio", lambda *_: None)
    return state


@pytest.fixture
def player(speakers):
    player = AudioPlayer(None, None, None)
    player.told = []
    for event in ("started", "finished"):
        player.playback_events.subscribe(event, lambda _name, event=event: player.told.append(event))
    speakers.while_opening = lambda: asyncio.run(player.stop_playback())
    return player


def _one_chunk():
    chunks = [b"\x00\x00" * 64]

    def fill(target):
        chunk = chunks.pop() if chunks else b""
        target[: len(chunk)] = chunk
        return len(chunk)

    return fill


def _elevenlabs(monkeypatch, player, finished):
    tts = ElevenLabs("key", "Computer")
    response = SimpleNamespace(iter_content=lambda chunk_size: iter([b"\x00\x00" * 64]), close=lambda: None)
    monkeypatch.setattr(tts, "_open_pcm_stream", lambda *_: (response, 24000))
    return tts._stream_audio("Hi", None, "v", player, "Computer", [], CONFIG, lambda: None, lambda: finished.append(True))


def test_a_whole_answer_stopped_before_it_began(speakers, player):
    finished = []
    stops = player.begin("Computer")
    player.start_playback(np.zeros(64), 48000, 1, lambda: finished.append(True), 1.0, stops)

    assert speakers.streams[0].calls == ["close"]
    assert not player.is_playing and player.stream is None
    assert player.told == ["finished"] and finished == [], "told once, by the stop"


def test_a_streamed_answer_stopped_before_it_began(speakers, player):
    async def run():
        player.begin("Computer")
        await player.stream_with_effects(_one_chunk(), CONFIG, "Computer")

    asyncio.run(run())
    assert speakers.streams[0].closed and player.raw_stream is None
    assert not player.is_playing
    assert "started" not in player.told


def test_an_elevenlabs_answer_stopped_before_it_began(speakers, player, monkeypatch):
    finished = []
    asyncio.run(_elevenlabs(monkeypatch, player, finished))

    assert speakers.streams[0].closed and not {"start", "write"} & set(speakers.streams[0].calls)
    assert not player.is_playing and player.raw_stream is None
    assert player.told == ["finished"] and finished == []


def test_the_next_answer_is_not_held_back_by_an_old_stop(speakers, player, monkeypatch):
    speakers.while_opening = None
    asyncio.run(player.stop_playback())
    finished = []

    player.start_playback(np.zeros(64), 48000, 1, lambda: finished.append("whole"), 1.0, player.begin("Computer"))
    asyncio.run(_elevenlabs(monkeypatch, player, finished))
    player.is_playing = False
    asyncio.run(player.stream_with_effects(_one_chunk(), CONFIG, "Computer"))

    assert [stream.calls.count("start") for stream in speakers.streams] == [1, 1, 1]
    assert finished == ["whole", True]


def test_an_answer_that_takes_over_from_another_starts(speakers, player):
    """The stop it does itself is not one against it."""
    speakers.while_opening = None
    player.begin("ATC")
    asyncio.run(player.stream_with_effects(_one_chunk(), CONFIG, "Computer"))
    assert "start" in speakers.streams[0].calls and player.told[:2] == ["finished", "started"]


def test_speakers_that_do_not_open_still_end_the_elevenlabs_answer(speakers, player, monkeypatch):
    def broken(*_, **__):
        raise ValueError("no speakers")

    monkeypatch.setattr(elevenlabs_module.audio_devices, "open_output", broken)
    finished = []
    with pytest.raises(ValueError):
        asyncio.run(_elevenlabs(monkeypatch, player, finished))
    assert finished == [True]
