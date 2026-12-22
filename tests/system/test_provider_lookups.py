"""The user sees the errors of the providers they picked, for the main, the support and the decision model, and none of
the others: every config names a model for each provider, used or not, and providers retire them all the time."""

import asyncio
from types import SimpleNamespace

import pytest
import requests

import wingman_core
from api.enums import ConversationProvider, DecisionModelProvider
from providers.decision_model import DecisionModelClient
from providers.llama_cpp_remote import LlamaCppRemote
from services import provider_errors
from wingman_core import WingmanCore


@pytest.fixture
def toasts(monkeypatch):
    shown = []
    monkeypatch.setattr(provider_errors.printr, "toast_error", shown.append)
    return shown


def _core(toasts, provider=ConversationProvider.WINGMAN_PRO, model="vendor/gone", key="key"):
    wingman = SimpleNamespace(
        config=SimpleNamespace(
            features=SimpleNamespace(conversation_provider=provider),
            openrouter=SimpleNamespace(conversation_model=model),
        )
    )

    async def retrieve(**_):
        return key

    core = WingmanCore.__new__(WingmanCore)
    core.printr = SimpleNamespace(toast_error=toasts.append, print=lambda *_, **__: None)
    core.tower = SimpleNamespace(wingmen=[wingman])
    core.secret_keeper = SimpleNamespace(retrieve=retrieve)
    return core


def _answers(monkeypatch, status, body=b"{}"):
    calls = []

    def get(url, **_):
        calls.append(url)
        response = requests.Response()
        response.status_code, response._content, response.url = status, body, url
        return response

    monkeypatch.setattr(wingman_core.requests, "get", get)
    return calls


def test_a_retired_model_nobody_uses_is_no_news(monkeypatch, toasts):
    # Every config names an OpenRouter model. When OpenRouter dropped it, everybody got a toast in their settings.
    _answers(monkeypatch, 404)
    assert asyncio.run(_core(toasts).get_openrouter_model_endpoints("vendor/gone")) is None
    other = _core(toasts, ConversationProvider.OPENROUTER, model="vendor/other")
    assert asyncio.run(other.get_openrouter_model_endpoints("vendor/gone")) is None
    assert toasts == []


def test_a_retired_model_in_use_asks_for_another_one(monkeypatch, toasts):
    _answers(monkeypatch, 404)
    asyncio.run(_core(toasts, ConversationProvider.OPENROUTER).get_openrouter_model_endpoints("vendor/gone"))
    assert len(toasts) == 1
    assert "vendor/gone" in toasts[0] and "select another" in toasts[0]


@pytest.mark.parametrize("provider", ["openrouter", "groq", "cerebras", "xai", "mistral", "openai", "wingman_pro"])
def test_an_outage_is_shown_for_the_provider_in_use_only(monkeypatch, toasts, provider):
    _answers(monkeypatch, 503)
    somebody_else = ConversationProvider.LOCAL_LLM
    for used, shown in ((somebody_else, 0), (ConversationProvider(provider), 1)):
        core = _core(toasts, used)
        core.settings_service = SimpleNamespace(
            settings=SimpleNamespace(wingman_pro=SimpleNamespace(base_url="https://backend.example"))
        )
        assert asyncio.run(getattr(core, f"get_{provider}_models")()) == []
        assert len(toasts) == shown


@pytest.mark.parametrize("status, body", [(401, b"{}"), (400, b'{"error": "Incorrect API key provided"}')])
def test_a_refused_key_is_the_users_to_fix(monkeypatch, toasts, status, body):
    _answers(monkeypatch, status, body)
    assert asyncio.run(_core(toasts).get_xai_models()) == []
    assert len(toasts) == 1 and "API key" in toasts[0]


def test_without_a_key_the_provider_is_not_asked(monkeypatch, toasts):
    calls = _answers(monkeypatch, 401)
    core = _core(toasts, key="")
    assert asyncio.run(core.get_openai_models()) == []
    assert asyncio.run(core.get_google_models()) == []
    assert calls == [] and toasts == []


def test_a_list_still_arrives(monkeypatch, toasts):
    _answers(monkeypatch, 200, b'{"data": [{"id": "a"}]}')
    assert asyncio.run(_core(toasts).get_groq_models()) == [{"id": "a"}]


# --- the models that work in the background --------------------------------------------


def _decision_client(monkeypatch, provider, answers):
    """A client whose server gives these answers in turn: a status, or None for no answer at all."""
    settings = SimpleNamespace(
        decision_model=SimpleNamespace(
            provider=provider,
            openrouter=SimpleNamespace(model="vendor/decider"),
            server=SimpleNamespace(endpoint="http://127.0.0.1:1", model=""),
        ),
        wingman_pro=SimpleNamespace(base_url="https://backend.example"),
    )
    client = DecisionModelClient(settings)
    monkeypatch.setattr(client, "_secret", lambda name: "key")

    def post(*_, **__):
        status = answers.pop(0)
        if status is None:
            raise requests.exceptions.ReadTimeout("too slow")
        response = requests.Response()
        response.status_code, response._content = status, b'{"answers": {}}'
        return response

    monkeypatch.setattr(requests.Session, "post", post)
    return client


def _decide(client, times):
    for _ in range(times):
        client.decide("hello", {"q": {"type": "noul"}})


def test_a_decision_model_that_refuses_the_key_is_told_once(monkeypatch, toasts):
    client = _decision_client(monkeypatch, DecisionModelProvider.OPENROUTER, [401, 401, 200, 404])
    _decide(client, 2)
    assert len(toasts) == 1 and "OpenRouter" in toasts[0] and "decision model" in toasts[0]
    _decide(client, 2)  # It works again, and then the model is gone: that is new.
    assert len(toasts) == 2


@pytest.mark.parametrize("provider", [DecisionModelProvider.SERVER, DecisionModelProvider.WINGMAN_PRO])
def test_a_slow_answer_is_no_news_but_an_outage_is(monkeypatch, toasts, provider):
    client = _decision_client(monkeypatch, provider, [None, None, 200, None, None, None, None])
    _decide(client, 5)
    assert toasts == []
    _decide(client, 2)
    assert len(toasts) == 1


def test_the_plans_limits_are_left_to_the_main_model(monkeypatch, toasts):
    client = _decision_client(monkeypatch, DecisionModelProvider.WINGMAN_PRO, [429, 429, 429, 401])
    _decide(client, 4)
    assert toasts == []


def test_a_support_server_that_is_not_running_is_told_once(toasts):
    server = LlamaCppRemote(
        SimpleNamespace(
            support_remote_host="http://127.0.0.1", support_remote_port=1,
            embed_remote_host="http://127.0.0.1", embed_remote_port=1,
        )
    )
    server._support_client = server._support_client.with_options(max_retries=0)
    for _ in range(2):
        assert server.support("text", system_prompt="prompt").text is None
    assert len(toasts) == 1 and "support model" in toasts[0]
