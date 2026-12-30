"""What an AI provider's refusal tells the user and the error report."""

import httpx
import openai
import pytest

from providers import open_ai as open_ai_module
from providers.open_ai import OpenAi
from services import error_reporting


def provider(monkeypatch, status=400, message="model is required"):
    """An OpenAI client whose server refuses everything, the toasts it shows
    and whether an exception was being handled when they were shown."""
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(status, json={"error": {"message": message, "type": "bad"}})

    provider = OpenAi(api_key="key", base_url="http://localhost:1234/v1")
    provider.client = openai.OpenAI(
        api_key="key",
        base_url="http://localhost:1234/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(answer)),
    )
    toasts, reported = [], []

    def toast_error(text):
        toasts.append(text)
        reported.append(open_ai_module.error_reporting.sys.exc_info()[1])

    monkeypatch.setattr(open_ai_module.printr, "toast_error", toast_error)
    return provider, toasts, reported, requests


@pytest.mark.parametrize("model", [None, ""])
def test_without_a_model_the_user_is_told_to_select_one(monkeypatch, model):
    server, toasts, reported, _ = provider(monkeypatch)
    assert server.ask([{"role": "user", "content": "Hi"}], model=model) is None
    assert toasts == [
        "No AI model is selected. Please select one in the settings of this Wingman."
    ]
    assert reported == [None]


def test_a_server_that_needs_no_model_name_still_answers(monkeypatch):
    server, toasts, _, _ = provider(monkeypatch, status=200)
    assert server.ask([{"role": "user", "content": "Hi"}], model=None) is not None
    assert toasts == []


def test_another_refusal_is_shown_as_it_is_and_names_the_model(monkeypatch):
    server, toasts, reported, _ = provider(monkeypatch, message="Bad thing")
    server.ask([{"role": "user", "content": "Hi"}], model="vendor/some-model")
    assert any("Bad thing" in t for t in toasts)
    assert reported[0].wingman_model == "vendor/some-model"


def test_an_error_that_has_nothing_to_do_with_the_model_is_not_blamed_on_it(monkeypatch):
    server, toasts, _, _ = provider(monkeypatch, status=503, message="Overloaded")
    server.ask([{"role": "user", "content": "Hi"}], model=None)
    assert not any("select one" in t for t in toasts)


@pytest.mark.parametrize(
    "setting, name",
    [
        ("gpt-6-luna", "gpt-6-luna"),
        ("qwen/qwen3-32b", "qwen/qwen3-32b"),
        ("~typesafe/jev-latest", "~typesafe/jev-latest"),
        ("gemma3:4b", "gemma3:4b"),
        ("C:\\Users\\Jane\\models\\llama.gguf", "llama.gguf"),
        ("/home/jane/llama.gguf", "llama.gguf"),
        ("~/llama.gguf", "llama.gguf"),
        ("http://192.168.1.5:8080/llama", "llama"),
        ("192.168.1.5:8080/llama", "llama"),
        ("registry.example.com/library/gemma3:4b", "gemma3:4b"),
        ("ft:gpt-4o-mini:my-company:pilot:abc", "ft:gpt-4o-mini"),
        ("", None),
        (None, None),
    ],
)
def test_only_the_name_of_the_model_goes_out(setting, name):
    error = ValueError()
    error_reporting.note_model(error, setting)
    assert getattr(error, "wingman_model", None) == name


@pytest.mark.parametrize(
    "model, effort",
    [
        ("gpt-6-sol", "none"),
        ("gpt-6-luna", "none"),
        # These refuse "none", or tools whatever it says.
        ("gpt-6.1-sol", None),
        ("gpt-6.1-terra", None),
        ("gpt-6.3-astra", None),
        ("gpt-5.6-luna", "none"),
        ("gpt-4.1-mini", None),
    ],
)
def test_reasoning_is_switched_off_where_tools_need_it(model, effort):
    expected = {"reasoning_effort": effort} if effort else {}
    assert OpenAi(api_key="key").get_minimal_reasoning_by_model(model) == expected

NOT_FOUND = "The model `gpt-4o` does not exist or you do not have access to it."


@pytest.mark.parametrize(
    "status, message, model",
    [
        (404, NOT_FOUND, "gpt-4o"),
        (404, "No endpoints found for openai/gpt-4.1-mini.", "openai/gpt-4.1-mini"),
        (400, "openai/gpt-4.1-mini is not a valid model ID", "openai/gpt-4.1-mini"),
        (404, 'model "gemma3:4b" not found, try pulling it first', "gemma3:4b"),
    ],
)
def test_a_model_the_provider_does_not_have_is_told_apart(monkeypatch, status, message, model):
    server, toasts, _, _ = provider(monkeypatch, status=status, message=message)
    with pytest.raises(open_ai_module.NotOfferedError, match=model):
        server.ask([{"role": "user", "content": "Hi"}], model=model)
    assert toasts == []


def test_a_wrong_address_is_not_blamed_on_the_model(monkeypatch):
    server, toasts, _, _ = provider(monkeypatch, status=404, message="Not Found")
    assert server.ask([{"role": "user", "content": "Hi"}], model="gpt-5.5") is None
    assert toasts
