"""Talking over a streamed answer stops its stream on Core's loop while the
thread that plays it stops and closes the same stream. The two at once are
PortAudio calls on a stream being freed: an access violation that took Core
down on Windows (3.3.5). One must wait for the other."""

import asyncio
import threading
import time
from types import SimpleNamespace

from providers import elevenlabs as elevenlabs_module
from providers.elevenlabs import ElevenLabs
from services import audio_player as audio_player_module
from services.audio_player import AudioPlayer

STOP_TAKES = 0.3
"""Longer than the 0.1 s in which a playback notices it was stopped."""


class FakeRawOutputStream:
    """Notes every call that starts while another one is still running."""

    def __init__(self, **kwargs):
        self.busy = threading.Lock()
        self.overlapping = []
        self.stopping = threading.Event()
        self.closed = False

    def _call(self, name: str, seconds: float = 0.0):
        if not self.busy.acquire(blocking=False):
            self.overlapping.append(name)
            return
        try:
            time.sleep(seconds)
        finally:
            self.busy.release()

    def start(self):
        pass

    def stop(self):
        self.stopping.set()
        self._call("stop", STOP_TAKES)

    def close(self):
        self._call("close")
        self.closed = True

    def write(self, chunk):
        pass

    # What sounddevice's own ``with`` does.
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *args):
        self.stop()
        self.close()


def _streams(monkeypatch, module) -> list:
    streams = []

    def raw_output_stream(**kwargs):
        streams.append(FakeRawOutputStream(**kwargs))
        return streams[-1]

    monkeypatch.setattr(module.sd, "RawOutputStream", raw_output_stream)
    return streams


def test_a_stopped_stream_is_not_closed_while_the_stop_runs(monkeypatch):
    streams = _streams(monkeypatch, audio_player_module)
    monkeypatch.setattr(AudioPlayer, "output_rate", staticmethod(lambda rate: rate))
    monkeypatch.setattr(AudioPlayer, "_save_generated_audio", lambda *args: None)
    player = AudioPlayer(None, None, None)
    config = SimpleNamespace(
        effects=[], play_beep=False, play_beep_apollo=False, volume=1.0
    )
    chunks = [b"\x00\x00" * 512]

    def next_chunk(target: bytearray) -> int:
        if not chunks:
            return 0
        chunk = chunks.pop()
        target[: len(chunk)] = chunk
        return len(chunk)

    # The wingman's own thread plays; it never ends by itself here.
    playback = threading.Thread(
        target=lambda: asyncio.run(
            player.stream_with_effects(next_chunk, config, "Computer")
        )
    )
    playback.start()
    deadline = time.monotonic() + 5
    while player.raw_stream is None and time.monotonic() < deadline:
        time.sleep(0.01)

    asyncio.run(player.stop_playback())
    playback.join(5)

    assert streams[0].closed
    assert streams[0].overlapping == []


def test_a_stopped_elevenlabs_stream_is_not_closed_while_the_stop_runs(monkeypatch):
    streams = _streams(monkeypatch, elevenlabs_module)
    player = AudioPlayer(None, None, None)
    stops = []
    loop = None

    class Response:
        def iter_content(self, chunk_size):
            yield b"\x00\x00" * 512
            # Core's loop starts to stop the stream; the writer finds out
            # with its next chunk, while that stop still runs.
            stops.append(asyncio.run_coroutine_threadsafe(player.stop_playback(), loop))
            streams[0].stopping.wait(5)
            yield b"\x00\x00" * 512

        def close(self):
            pass

    tts = ElevenLabs("key", "Computer")
    monkeypatch.setattr(tts, "_open_pcm_stream", lambda *args: (Response(), 24000))

    async def run():
        nonlocal loop
        loop = asyncio.get_running_loop()
        await tts._stream_audio(
            "Hallo", None, "voice", player, "Computer", [], SimpleNamespace(volume=1.0),
            lambda: None, lambda: None,
        )
        await asyncio.wrap_future(stops[0])

    asyncio.run(run())

    assert streams[0].closed
    assert streams[0].overlapping == []


def test_resume_leaves_a_stream_alone_that_closed_in_the_meantime():
    player = AudioPlayer(None, None, None)
    stream = FakeRawOutputStream()
    started = []
    stream.start = lambda: started.append(True)
    player.raw_stream = stream

    async def run():
        await player.pause_playback()
        player.close_stream(stream)
        await player.resume_playback()

    asyncio.run(run())

    assert started == []
