"""Google lists a model without naming what it supports now and then. The user
got "Google did not send its list of models" and no model to choose."""

from types import SimpleNamespace

from google.genai import types

from providers import google as google_module
from providers.google import GoogleGenAI


def test_a_model_without_supported_actions_does_not_break_the_list(monkeypatch):
    listed = [
        types.Model(name="models/chat", supported_actions=["countTokens", "generateContent"]),
        types.Model(name="models/unknown"),
        types.Model(name="models/embedding", supported_actions=["embedContent"]),
        types.Model(name="models/chat-2", supported_actions=["generateContent"]),
    ]
    client = SimpleNamespace(models=SimpleNamespace(list=lambda: listed), close=lambda: None)
    monkeypatch.setattr(google_module.genai, "Client", lambda **_: client)
    google = object.__new__(GoogleGenAI)
    google._api_key = "key"

    assert [m.name for m in google.get_available_models()] == ["models/chat", "models/chat-2"]
