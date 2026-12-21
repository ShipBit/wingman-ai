"""A model OpenRouter dropped is named in the toast, instead of a raw HTTP error."""

import asyncio
from types import SimpleNamespace

import wingman_core
from wingman_core import WingmanCore


def test_a_dropped_model_asks_for_another_one(monkeypatch):
    toasts = []
    core = SimpleNamespace(printr=SimpleNamespace(toast_error=toasts.append))
    monkeypatch.setattr(wingman_core.requests, "get", lambda **_: SimpleNamespace(status_code=404))

    result = asyncio.run(WingmanCore.get_openrouter_model_endpoints(core, "vendor/gone"))

    assert result is None
    assert len(toasts) == 1
    assert "vendor/gone" in toasts[0] and "select another" in toasts[0]
