"""Built-in PocketTTS voices are downloaded per language into custom_voices.

pocket-tts ships per-language voice-state safetensors for its predefined
voices (alba, marius, ...); embeddings from different models are mutually
incompatible. The provider downloads the file matching the *active* model as
``<voice>.<model_id>.safetensors`` into the custom voices directory and
resolves it exactly like a cloned custom voice from there on. Built-in names
must never resolve to raw audio or an untagged legacy file.
"""

import asyncio

import pytest

from api.enums import PocketTtsQuality, SpokenLanguage
from api.interface import PocketTTSSettings
from providers.pocket_tts import PocketTTS


def write_voice(path, **metadata):
    """A real (tiny) voice file, stamped like Wingman stamps them."""
    import torch
    from safetensors.torch import save_file

    save_file({"transformer.layers.0.self_attn/cache": torch.zeros(1)}, str(path),
              metadata=metadata or None)


def current_clone(path):
    from providers.pocket_tts import CLONE_STAMP, PocketTTS

    write_voice(path, **{PocketTTS._CLONED_BY: CLONE_STAMP})


def make_provider(tmp_path, monkeypatch, model="german"):
    voices_dir = tmp_path / "custom_voices"
    voices_dir.mkdir(exist_ok=True)
    models_dir = tmp_path / "models"
    models_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(
        "providers.pocket_tts.get_custom_voices_dir", lambda: str(voices_dir)
    )
    monkeypatch.setattr(
        "providers.pocket_tts.get_pocket_tts_models_dir", lambda: str(models_dir)
    )
    # The model follows the spoken language; a YAML file is a custom model.
    custom = model if model.endswith(".yaml") else None
    language = {"german": SpokenLanguage.DE}.get(model, SpokenLanguage.EN)
    settings = PocketTTSSettings(
        enable=True,
        run_locally=True,
        quality=PocketTtsQuality.STANDARD,
        custom_model=custom,
        host="localhost",
        port=5002,
    )
    provider = PocketTTS(settings=settings, spoken_language=language, defer_load=True)
    return provider, voices_dir


@pytest.fixture
def recorded_downloads(monkeypatch):
    """Replace the real downloader with one that records URLs and writes a stub."""
    calls = []

    def fake_download(url, dest, log=None):
        calls.append(url)
        write_voice(dest)  # as Kyutai ships them: no Wingman metadata

    monkeypatch.setattr("providers.pocket_tts.download_url_to_path", fake_download)
    return calls


def test_builtin_resolves_strictly_to_tagged_file(tmp_path, monkeypatch):
    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    # Decoys that must all be ignored for a built-in name: raw audio, a legacy
    # untagged file, and another language's embedding.
    (voices_dir / "alba.wav").write_bytes(b"x")
    (voices_dir / "alba.safetensors").write_bytes(b"x")
    (voices_dir / "alba.english_2026-09.safetensors").write_bytes(b"x")

    resolved = provider._resolve_voice_path("alba")
    assert resolved == str(voices_dir / "alba.german.safetensors")


def test_ensure_builtin_voice_downloads_per_language(
    tmp_path, monkeypatch, recorded_downloads
):
    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")

    dest = provider._ensure_builtin_voice("alba")

    assert dest == str(voices_dir / "alba.german.safetensors")
    assert (voices_dir / "alba.german.safetensors").exists()
    assert len(recorded_downloads) == 1
    url = recorded_downloads[0]
    # Derived from the library's own pinned URI: public repo, per-language path.
    assert url.startswith(
        "https://huggingface.co/kyutai/pocket-tts-without-voice-cloning/resolve/"
    )
    assert url.endswith("/languages/german/embeddings/alba.safetensors")


def test_ensure_builtin_voice_skips_download_when_cached(
    tmp_path, monkeypatch, recorded_downloads
):
    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    from pocket_tts.utils.utils import get_predefined_voice
    from providers.pocket_tts import PocketTTS

    write_voice(
        voices_dir / "alba.german.safetensors",
        **{PocketTTS._DOWNLOADED_FROM: get_predefined_voice(language="german", name="alba")},
    )

    provider._ensure_builtin_voice("alba")

    assert recorded_downloads == []


def test_a_builtin_from_another_revision_is_downloaded_again(
    tmp_path, monkeypatch, recorded_downloads
):
    """What a pocket-tts bump that moves the embeddings looks like on disk."""
    from providers.pocket_tts import PocketTTS

    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    old = "hf://kyutai/pocket-tts-without-voice-cloning/languages/german/embeddings/alba.safetensors@old"
    write_voice(voices_dir / "alba.german.safetensors", **{PocketTTS._DOWNLOADED_FROM: old})

    provider._ensure_builtin_voice("alba")

    assert len(recorded_downloads) == 1
    meta = PocketTTS._voice_file_metadata(str(voices_dir / "alba.german.safetensors"))
    assert meta[PocketTTS._DOWNLOADED_FROM] != old


def test_ensure_builtin_voice_rejects_custom_model_config(
    tmp_path, monkeypatch, recorded_downloads
):
    provider, _ = make_provider(tmp_path, monkeypatch, model="my_config.yaml")

    with pytest.raises(ValueError, match="custom model"):
        provider._ensure_builtin_voice("alba")
    assert recorded_downloads == []


def test_get_available_voices_hides_builtin_stems(tmp_path, monkeypatch):
    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    (voices_dir / "alba.german.safetensors").write_bytes(b"x")
    (voices_dir / "Bob.german.safetensors").write_bytes(b"x")
    (voices_dir / "Carol.wav").write_bytes(b"x")

    voices = asyncio.run(provider.get_available_voices())

    builtin_ids = [v.id for v in voices if v.provider == "pocket_tts"]
    custom_ids = [v.id for v in voices if v.provider == "custom_voices"]
    assert builtin_ids.count("alba") == 1
    assert sorted(custom_ids) == ["Bob", "Carol"]


def failing_download(error):
    """A downloader that fails like the real one: its own RuntimeError with
    the last attempt's error as the cause."""

    def download(url, dest, log=None):
        raise RuntimeError(f"Could not download {url}: {error}") from error

    return download


def test_get_voice_state_surfaces_download_failure(tmp_path, monkeypatch):
    import requests

    from providers.pocket_tts import BuiltinVoiceDownloadError

    provider, _ = make_provider(tmp_path, monkeypatch, model="german")
    provider.model = object()
    monkeypatch.setattr(
        "providers.pocket_tts.download_url_to_path",
        failing_download(requests.ConnectionError("offline")),
    )

    with pytest.raises(BuiltinVoiceDownloadError, match="Check your internet connection"):
        provider.get_voice_state("alba")


def _http_404():
    import requests

    response = requests.Response()
    response.status_code = 404
    return requests.HTTPError("404 Client Error: Not Found", response=response)


@pytest.mark.parametrize("error", [PermissionError("access denied"), _http_404()])
def test_a_failure_that_is_no_network_error_does_not_blame_the_internet(
    tmp_path, monkeypatch, error
):
    """A file the disk refuses, or one the server does not have any more:
    the connection works, so the message must not send the user to it."""
    provider, _ = make_provider(tmp_path, monkeypatch, model="german")
    provider.model = object()
    monkeypatch.setattr(
        "providers.pocket_tts.download_url_to_path", failing_download(error)
    )

    with pytest.raises(ValueError) as raised:
        provider.get_voice_state("alba")
    assert "internet" not in str(raised.value)
    assert str(error) in str(raised.value)


def test_a_builtin_voice_on_a_custom_model_is_a_warning(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from api.enums import LogType
    from providers.pocket_tts import BuiltinVoiceUnavailableError

    provider, _ = make_provider(tmp_path, monkeypatch, model="my_config.yaml")
    provider.model = object()
    lines = []
    provider.printr = SimpleNamespace(print=lambda text, color=None, **kw: lines.append(color))

    with pytest.raises(BuiltinVoiceUnavailableError, match="custom model"):
        provider.get_voice_state("alba")
    assert lines == [LogType.WARNING]


def test_get_voice_state_redownloads_stale_builtin_file(tmp_path, monkeypatch):
    """A built-in embedding that fails to import (e.g. stale after a pocket-tts
    bump) is deleted, re-downloaded once and loaded again — without ever
    falling back to cloning from a same-named audio file."""
    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    stale = voices_dir / "alba.german.safetensors"
    # Stamped with the current source, so only the failing load reveals it.
    from pocket_tts.utils.utils import get_predefined_voice
    from providers.pocket_tts import PocketTTS

    write_voice(
        stale,
        **{PocketTTS._DOWNLOADED_FROM: get_predefined_voice(language="german", name="alba")},
    )
    # Decoy: must NOT be used as a re-clone source for a built-in name.
    (voices_dir / "alba.wav").write_bytes(b"x")

    downloads = []

    def fake_download(url, dest, log=None):
        downloads.append(url)
        write_voice(dest)

    monkeypatch.setattr("providers.pocket_tts.download_url_to_path", fake_download)

    class FakeModel:
        def __init__(self):
            self.attempts = 0

        def get_state_for_audio_prompt(self, path, truncate=False):
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("incompatible safetensors")
            return {"state": "ok"}

    provider.model = FakeModel()

    state = provider.get_voice_state("alba")

    assert state == {"state": "ok"}
    assert len(downloads) == 1
    # Re-downloaded and stamped with where it came from.
    assert PocketTTS._voice_file_metadata(str(stale))[PocketTTS._DOWNLOADED_FROM]
    assert provider.model.attempts == 2


def test_a_replaced_wav_makes_its_cache_stale(tmp_path, monkeypatch):
    import os, time
    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    cache = voices_dir / "Joe.german.safetensors"
    wav = voices_dir / "Joe.wav"
    wav.write_bytes(b"old")
    current_clone(cache)
    old = time.time() - 100
    os.utime(wav, (old, old))
    # Fresh cache: resolved to it, nothing to precompute. (ctime of the wav is
    # "now", so push the cache after it.)
    os.utime(cache, (time.time() + 10, time.time() + 10))
    assert provider._resolve_voice_path("Joe") == str(cache)
    assert provider.list_custom_voices_needing_precompute() == []

    # The user drops in a new recording: the cache is older than it now.
    os.utime(cache, (old, old))
    wav.write_bytes(b"new")
    assert provider._resolve_voice_path("Joe") == str(wav)
    assert provider.list_custom_voices_needing_precompute() == ["Joe"]


def test_a_clone_from_another_pocket_tts_is_stale(tmp_path, monkeypatch):
    import os, time
    from providers.pocket_tts import PocketTTS

    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    wav = voices_dir / "Joe.wav"
    wav.write_bytes(b"audio")
    cache = voices_dir / "Joe.german.safetensors"
    later = time.time() + 10

    for stamp in ({}, {PocketTTS._CLONED_BY: "2.1.0"}):  # before 3.2.4 / older library
        write_voice(cache, **stamp)
        os.utime(cache, (later, later))
        assert provider._resolve_voice_path("Joe") == str(wav)
        assert provider.list_custom_voices_needing_precompute(only_stale=True) == ["Joe"]

    current_clone(cache)
    os.utime(cache, (later, later))
    assert provider._resolve_voice_path("Joe") == str(cache)
    assert provider.list_custom_voices_needing_precompute() == []


class CloningModel:
    """Clones to the first sample of the recording, so a test can tell which
    recording a state came from, and counts what it was asked for."""

    config = type("C", (), {"mimi": type("M", (), {"sample_rate": 24000})})()

    def __init__(self):
        self.cloned = 0
        self.loaded = 0

    def get_state_for_audio_prompt(self, prompt, truncate=False):
        if isinstance(prompt, str):
            from safetensors.torch import load_file

            self.loaded += 1
            return {"attn": {"cache": load_file(prompt)["attn/cache"]}}
        self.cloned += 1
        return {"attn": {"cache": prompt.flatten()[:1].clone()}}


def make_cloning_provider(tmp_path, monkeypatch):
    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    provider.model = CloningModel()
    provider._loaded_model_id = "german"
    return provider, voices_dir


def record(path, level: float):
    import numpy as np
    import soundfile as sf

    sf.write(str(path), np.full(24000, level, dtype=np.float32), 24000, subtype="FLOAT")


def test_a_cloned_voice_is_found_again_in_memory(tmp_path, monkeypatch):
    provider, voices_dir = make_cloning_provider(tmp_path, monkeypatch)
    record(voices_dir / "Joe.wav", 0.5)

    first = provider.get_voice_state("Joe")

    assert provider.get_voice_state("Joe") is first
    assert (provider.model.cloned, provider.model.loaded) == (1, 0)
    assert list(provider.voice_cache) == [str(voices_dir / "Joe.german.safetensors")]


def test_a_replaced_recording_stays_replaced(tmp_path, monkeypatch):
    """The new clone was kept under the recording and the old one under the
    voice file, so the second answer spoke with the old voice again."""
    import os, time

    provider, voices_dir = make_cloning_provider(tmp_path, monkeypatch)
    record(voices_dir / "Joe.wav", 0.5)
    provider.get_voice_state("Joe")

    long_ago = time.time() - 100
    os.utime(voices_dir / "Joe.german.safetensors", (long_ago, long_ago))
    record(voices_dir / "Joe.wav", 0.25)

    spoken_with = [float(provider.get_voice_state("Joe")["attn"]["cache"][0]) for _ in range(2)]
    assert spoken_with == [0.25, 0.25]


def test_preparing_all_voices_keeps_none_in_memory(tmp_path, monkeypatch):
    provider, voices_dir = make_cloning_provider(tmp_path, monkeypatch)
    for name in ("Ann", "Joe"):
        record(voices_dir / f"{name}.wav", 0.5)

    assert provider.precompute_custom_voices()["succeeded"] == 2

    assert not provider.voice_cache
    assert provider.list_custom_voices_needing_precompute() == []
    provider.get_voice_state("Joe")
    assert (provider.model.cloned, provider.model.loaded) == (2, 1)


def test_during_a_model_switch_nothing_is_cloned_under_the_new_name(tmp_path, monkeypatch):
    import numpy as np
    import soundfile as sf

    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    wav = voices_dir / "Joe.wav"
    sf.write(str(wav), np.zeros(24000, dtype=np.float32), 24000)

    class FakeModel:
        config = type("C", (), {"mimi": type("M", (), {"sample_rate": 24000})})()

        def get_state_for_audio_prompt(self, audio, truncate=False):
            return {"state": "ok"}

    provider.model = FakeModel()
    provider._loaded_model_id = "english_2026-09"  # still loaded, settings say german
    provider._switch_pending = True

    assert provider.get_status()["is_loading"]
    assert provider._clone_from_audio_and_cache(str(wav)) == {"state": "ok"}
    assert not (voices_dir / "Joe.german.safetensors").exists()


def test_a_voice_with_a_recording_continues_the_piece_before(tmp_path, monkeypatch):
    import numpy as np
    import soundfile as sf
    import torch

    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    sf.write(str(voices_dir / "Joe.wav"), np.full(24000 * 12, 0.3, dtype=np.float32), 24000)
    prompts = []

    class FakeModel:
        sample_rate = 24000

        def get_state_for_audio_prompt(self, audio, truncate=False):
            prompts.append(audio)
            return {"continued": True}

    provider.model = FakeModel()
    voice = {"voice": True}
    previous = torch.ones(24000 * 5)

    assert provider._continued_state(voice, "Joe", previous) == {"continued": True}
    # The recording first, then the end of the piece before, as one prompt.
    assert prompts[0].shape[0] == 1 and prompts[0][0, -1] == 1
    # Kyutai's built-in voices have no recording: they start from the voice.
    assert provider._continued_state(voice, "alba", previous) is voice


def test_a_voice_without_its_recording_shows_whether_it_still_fits(tmp_path, monkeypatch):
    from api.enums import VoiceCloneState
    from providers.pocket_tts import POCKET_TTS_VERSION

    provider, voices_dir = make_provider(tmp_path, monkeypatch, model="german")
    (voices_dir / "Rec.wav").write_bytes(b"x")  # recording: Wingman clones it again
    write_voice(voices_dir / "Rec.german.safetensors")
    current_clone(voices_dir / "Fresh.german.safetensors")
    write_voice(voices_dir / "Old.german.safetensors", **{PocketTTS._CLONED_BY: POCKET_TTS_VERSION})
    write_voice(voices_dir / "Gone.english_2026-09.safetensors")

    states = {v.id: v.clone_state for v in asyncio.run(provider.get_available_voices()) if v.provider == "custom_voices"}
    assert states == {
        "Rec": VoiceCloneState.CURRENT,
        "Fresh": VoiceCloneState.CURRENT,
        "Old": VoiceCloneState.OUTDATED,
        "Gone": VoiceCloneState.MISSING,
    }
