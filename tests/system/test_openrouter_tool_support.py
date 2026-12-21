"""What OpenRouter says about a model decides whether it gets tools."""

import asyncio
from types import SimpleNamespace

import pytest
import requests

from services.provider_factory import ProviderFactory

MODEL = "~vendor/latest"
WITH_TOOLS = {"id": MODEL, "supported_parameters": ["tools"], "context_length": 32000}
WITHOUT_TOOLS = {"id": MODEL, "supported_parameters": ["max_tokens"], "context_length": 8000}
OTHER = {"id": "vendor/other", "supported_parameters": ["max_tokens"], "context_length": 1000}


@pytest.mark.parametrize(
    "endpoints, listed, expected",
    [
        ([WITH_TOOLS], [], (True, 32000)),
        ([WITHOUT_TOOLS], [], (False, 8000)),
        ([], [OTHER, WITH_TOOLS], (True, 32000)),
        ([], [OTHER, WITHOUT_TOOLS], (False, 8000)),
        ([], [OTHER], (True, None)),
    ],
    ids=["tools", "no tools", "alias with tools", "alias without tools", "unknown"],
)
def test_tools_are_only_left_out_when_openrouter_says_so(monkeypatch, endpoints, listed, expected):
    def get(url, **_):
        data = {"endpoints": endpoints} if url.endswith("/endpoints") else listed
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": data})

    monkeypatch.setattr(requests, "get", get)
    factory = SimpleNamespace(_config=SimpleNamespace(openrouter=SimpleNamespace(conversation_model=MODEL)))

    assert asyncio.run(ProviderFactory._check_openrouter_endpoints(factory, "key")) == expected
