"""ElevenLabs talks to the HTTP API directly: tier fallback for PCM streaming,
voice lookup by name, speed and the language hint."""

import asyncio

import pytest

import providers.elevenlabs as elevenlabs
from api.interface import ElevenlabsConfig

GERMAN = elevenlabs.GERMAN_ELEVENLABS_VOICE["id"]


class FakeResponse:
    def __init__(self, status_code: int, body=None, content: bytes = b""):
        self.status_code = status_code
        self._body = body or {}
        self.content = content
        self.text = str(self._body)
        self.closed = False

    def json(self):
        return self._body

    def close(self):
        self.closed = True


def make_config(model: str = "eleven_v4", **voice) -> ElevenlabsConfig:
    return ElevenlabsConfig(
        model=model,
        voice=voice,
        voice_settings={
            "stability": 0.71,
            "similarity_boost": 0.8,
            "style": 0.1,
            "use_speaker_boost": True,
            "speed": 1.1,
        },
        output_streaming=True,
        use_tts_prompt=False,
        tts_prompt="",
    )


@pytest.fixture(autouse=True)
def clean_caches():
    elevenlabs._pcm_format_by_key.clear()
    elevenlabs._lookup_cache.clear()
    elevenlabs._german_voice_refused.clear()
    yield
    elevenlabs._pcm_format_by_key.clear()
    elevenlabs._lookup_cache.clear()
    elevenlabs._german_voice_refused.clear()


def test_stream_falls_back_to_24khz_below_pro_and_remembers_it(monkeypatch):
    asked: list[str] = []

    def fake_post(url, params, **kwargs):
        asked.append(params["output_format"])
        if params["output_format"] == "pcm_44100":
            return FakeResponse(
                403,
                {"detail": {"code": "subscription_required", "message": "Pro only"}},
            )
        return FakeResponse(200)

    monkeypatch.setattr(elevenlabs.requests, "post", fake_post)
    provider = elevenlabs.ElevenLabs("key", "Bob")

    _, sample_rate = provider._open_pcm_stream("Hi.", make_config(id="v1"), "v1")
    assert sample_rate == 24000

    _, sample_rate = provider._open_pcm_stream("Hi.", make_config(id="v1"), "v1")
    assert sample_rate == 24000
    assert asked == ["pcm_44100", "pcm_24000", "pcm_24000"]


def test_other_403_is_an_error(monkeypatch):
    monkeypatch.setattr(
        elevenlabs.requests,
        "post",
        lambda *a, **k: FakeResponse(
            403, {"detail": {"code": "quota_exceeded", "message": "No credits left"}}
        ),
    )
    provider = elevenlabs.ElevenLabs("key", "Bob")

    with pytest.raises(ValueError, match="No credits left"):
        provider._open_pcm_stream("Hi.", make_config(id="v1"), "v1")


def test_voice_found_by_name_across_pages(monkeypatch):
    pages = {
        None: {"voices": [{"voice_id": "a", "name": "Alice"}], "has_more": True, "next_page_token": "p2"},
        "p2": {"voices": [{"voice_id": "b", "name": "Bob"}], "has_more": False},
    }

    def fake_request(method, url, params=None, **kwargs):
        return FakeResponse(200, pages[params.get("next_page_token")])

    monkeypatch.setattr(elevenlabs.requests, "request", fake_request)
    provider = elevenlabs.ElevenLabs("key", "Bob")

    assert provider._get_voice_id(make_config(name="bob")) == "b"
    with pytest.raises(ValueError, match="not found"):
        provider._get_voice_id(make_config(name="Carol"))


def test_language_code_only_goes_to_a_model_that_lists_it(monkeypatch):
    models = [
        {"model_id": "eleven_v4", "languages": [{"language_id": "de", "name": "German"}]},
        {"model_id": "eleven_turbo_v2", "languages": [{"language_id": "en", "name": "English"}]},
    ]
    monkeypatch.setattr(
        elevenlabs.requests, "request", lambda *a, **k: FakeResponse(200, models)
    )
    provider = elevenlabs.ElevenLabs("key", "Bob")

    payload = provider._tts_payload("Hallo.", make_config(id="v1"), "de")
    assert payload["language_code"] == "de"
    assert payload["voice_settings"]["speed"] == 1.1

    payload = provider._tts_payload("Hallo.", make_config("eleven_turbo_v2", id="v1"), "de")
    assert "language_code" not in payload
    assert "style" not in payload["voice_settings"]


def test_short_name_finds_the_elevenlabs_voice_before_an_own_one(monkeypatch):
    page = {
        "voices": [
            {"voice_id": "own", "name": "Bob - deep voice", "category": "generated"},
            {"voice_id": "stock", "name": "Bob - Dominant, Firm", "category": "premade"},
            {"voice_id": "exact", "name": "Bobby", "category": "cloned"},
        ],
        "has_more": False,
    }
    monkeypatch.setattr(
        elevenlabs.requests, "request", lambda *a, **k: FakeResponse(200, page)
    )
    provider = elevenlabs.ElevenLabs("key", "Bob")

    assert provider._get_voice_id(make_config(name="Bob")) == "stock"
    assert provider._get_voice_id(make_config(name="bobby")) == "exact"


@pytest.mark.parametrize(
    "status, code, voice_id, spoken",
    [
        (402, "paid_plan_required", GERMAN, [GERMAN, "adam-id", "adam-id"]),
        (404, "voice_not_found", GERMAN, [GERMAN, "adam-id", "adam-id"]),
        (403, "voice_access_denied", GERMAN, [GERMAN, "adam-id", "adam-id"]),
        (403, "subscription_required", GERMAN, [GERMAN, "adam-id", "adam-id"]),
        # Used up credits are reported: Adam could not speak either.
        (402, "insufficient_credits", GERMAN, [GERMAN, GERMAN]),
        # A voice the user picked is reported, never replaced.
        (402, "paid_plan_required", "mine", ["mine", "mine"]),
    ],
)
def test_a_refused_german_voice_falls_back_to_adam(monkeypatch, status, code, voice_id, spoken):
    asked: list[str] = []
    warnings: list[str] = []

    def fake_request(method, url, **kwargs):
        if url.endswith("/v2/voices"):
            return FakeResponse(200, {"voices": [{"voice_id": "adam-id", "name": "Adam"}]})
        if url.endswith("/v1/models"):
            return FakeResponse(200, [])
        asked.append(url.rsplit("/", 1)[1])
        if asked[-1] == "adam-id":
            return FakeResponse(200)
        return FakeResponse(status, {"detail": {"code": code, "message": "no"}})

    monkeypatch.setattr(elevenlabs.requests, "request", fake_request)
    provider = elevenlabs.ElevenLabs("key", "Computer")
    monkeypatch.setattr(provider.printr, "toast_warning", warnings.append)
    monkeypatch.setattr(provider.printr, "toast_error", lambda text: None)

    for _ in range(2):
        asyncio.run(
            provider.play_audio(
                "Hallo.", make_config(id=voice_id), None, None, "Computer", stream=False
            )
        )

    assert asked == spoken
    assert len(warnings) == (1 if "adam-id" in spoken else 0)


@pytest.mark.parametrize("code", ["paid_plan_required", "voice_access_denied"])
def test_a_refused_stream_keeps_its_error_code(monkeypatch, code):
    monkeypatch.setattr(
        elevenlabs.requests,
        "post",
        lambda *a, **k: FakeResponse(403, {"detail": {"code": code, "message": "no"}}),
    )
    provider = elevenlabs.ElevenLabs("key", "Computer")

    with pytest.raises(ValueError) as error:
        provider._open_pcm_stream("Hallo.", make_config(id=GERMAN), GERMAN)

    assert elevenlabs._voice_refused(error.value)
