"""A clip transcribed during the release grace, and what happens to its text."""

import threading

import numpy as np
import pytest
import soundfile

from services.audio import transcription_worker as module
from services.audio.transcription_worker import TranscriptionWorker
from services.audio.voice_gate import Utterance


class Stt:
    """Hears the length of the recording."""

    def __init__(self):
        self.calls = 0
        self.go = threading.Event()
        self.go.set()

    def transcribe(self, wav_path):
        self.go.wait(5)
        self.calls += 1
        frames = soundfile.info(wav_path).frames
        if frames == 13:
            raise RuntimeError("model gone")
        return str(frames) if frames > 10 else None


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "get_writable_dir", lambda _name: str(tmp_path))
    return TranscriptionWorker(Stt())


def clip(length):
    return Utterance(np.linspace(0, 0.5, length, dtype=np.float32))


def heard(worker, *utterances):
    """The texts handed on for the utterances, in order."""
    texts = []
    for utterance in utterances:
        worker.submit_utterance(utterance, lambda text, _benchmark: texts.append(text))
    worker._executor.submit(lambda: None).result(5)
    return texts


def test_the_same_clip_is_transcribed_once(worker):
    worker.transcribe_ahead(clip(100))
    assert heard(worker, clip(100)) == ["100"]
    assert worker.stt_service.calls == 1


def test_the_text_of_a_shorter_clip_is_never_used(worker):
    worker.transcribe_ahead(clip(100))
    assert heard(worker, clip(150)) == ["150"]


def test_a_clip_ahead_is_used_for_one_utterance_only(worker):
    worker.transcribe_ahead(clip(100))
    assert heard(worker, clip(120), clip(100)) == ["120", "100"]


def test_the_order_of_utterances_is_kept(worker):
    worker.stt_service.go.clear()
    texts = []
    worker.submit_utterance(clip(200), lambda text, _b: texts.append(text))
    worker.transcribe_ahead(clip(100))
    worker.stt_service.go.set()
    worker.submit_utterance(clip(100), lambda text, _b: texts.append(text))
    worker._executor.submit(lambda: None).result(5)
    assert texts == ["200", "100"]


@pytest.mark.parametrize("length", [5, 13])
def test_noise_and_failures_hand_on_nothing(worker, length):
    worker.transcribe_ahead(clip(length))
    assert heard(worker, clip(length), clip(50)) == ["50"]
