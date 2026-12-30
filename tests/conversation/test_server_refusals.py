"""What a provider or the user's own server refuses although nothing is wrong with it: two messages of one role in a
row, and a tool call when words were asked for. The request goes again in a form the server takes. A refusal that stays
one names the server it came from, not OpenAI."""

from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from openai import BadRequestError, InternalServerError

import providers.open_ai as open_ai_module
from providers.open_ai import BaseOpenAi, OpenAi, join_same_roles, server_name

LOCAL, GROQ = "http://localhost:1234/v1/", "https://api.groq.com/openai/v1/"
TOOLS = [{"type": "function", "function": {"name": "execute_command", "parameters": {}}}]
CALL = {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "x", "arguments": "{}"}}]}
RESULT = {"role": "tool", "tool_call_id": "1", "content": "OK"}
ALTERNATE = "Jinja Exception: After the optional system message, conversation roles must alternate user and assistant roles except for tool calls and results."


def refused(message, url=LOCAL, code=None, status=400):
    response = httpx.Response(status, request=httpx.Request("POST", url + "chat/completions"))
    kind = BadRequestError if status == 400 else InternalServerError
    body = {"message": message, "type": "invalid_request_error", "code": code}
    return kind(f"Error code: {status} - {{'error': {body}}}", response=response, body=body)


@pytest.fixture(autouse=True)
def toasts(monkeypatch):
    shown = []
    for known in ("_models_without_tools", "_models_with_strict_roles"):
        monkeypatch.setattr(BaseOpenAi, known, set())
    monkeypatch.setattr(open_ai_module, "printr", SimpleNamespace(print=lambda *_, **__: None, toast_error=shown.append))
    return shown


def provider(*answers, url=LOCAL):
    """Gives the answers one after the other and keeps the requests."""
    openai, sent, left = OpenAi.__new__(OpenAi), [], list(answers)

    def create(**request):
        sent.append(deepcopy(request))
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    openai.client = SimpleNamespace(base_url=url, chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return openai, sent


def user(text):
    return {"role": "user", "content": text}


@pytest.mark.parametrize("status", [400, 500])
def test_a_strict_model_gets_one_message_per_role(toasts, status):
    openai, sent = provider(refused(ALTERNATE, status=status), "answer", "answer")
    messages = [{"role": "system", "content": "s"}, user("[note]"), user("Hello")]
    before = deepcopy(messages)

    assert openai.ask(messages=messages, model="m", tools=TOOLS) == "answer"
    assert sent[1]["messages"] == [{"role": "system", "content": "s"}, user("[note]\n\nHello")]
    assert sent[1]["tools"] == TOOLS
    assert messages == before, "the history is not the request"
    assert toasts == []

    openai.ask(messages=messages, model="m", tools=TOOLS)
    assert len(sent) == 3 and len(sent[2]["messages"]) == 2, "known now, so not refused first"


def test_everybody_elses_request_stays_as_it_is():
    messages = [user("[note]"), user("Hello")]
    BaseOpenAi._models_with_strict_roles.add((LOCAL, "m"))
    openai, sent = provider("answer", url=GROQ)
    openai.ask(messages=messages, model="m")
    assert sent[0]["messages"] == messages


def test_a_strict_model_that_still_refuses_is_asked_no_third_time(toasts):
    openai, sent = provider(refused(ALTERNATE), refused(ALTERNATE))
    assert openai.ask(messages=[user("a"), user("b")], model="m") is None
    assert len(sent) == 2 and toasts


def test_tool_calls_and_their_results_stay_together():
    messages = [user("a"), {"role": "assistant", "content": "One moment."}, CALL, RESULT, {**RESULT, "tool_call_id": "2"},
                {"role": "assistant", "content": "Done."}, user("b")]
    assert join_same_roles(messages) == messages


def test_messages_that_are_objects_or_hold_a_picture_are_joined():
    picture = {"type": "image_url", "image_url": {"url": "data:"}}
    said = SimpleNamespace(role="assistant", content="One.", tool_calls=None)
    assert join_same_roles([user("Look"), user([picture]), said, {"role": "assistant", "content": "Two."}]) == [
        user([{"type": "text", "text": "Look"}, picture]),
        {"role": "assistant", "content": "One.\n\nTwo."},
    ]


CALLED_ANYWAY = "Tool choice is none, but model called a tool"


def test_a_model_that_calls_a_tool_instead_of_answering_is_asked_once_more_without_tools(toasts):
    openai, sent = provider(refused(CALLED_ANYWAY, GROQ, "tool_use_failed"), "answer", url=GROQ)
    assert openai.ask(messages=[], model="m", tools=TOOLS, tool_choice="none") == "answer"
    assert ["tools" in request for request in sent] == [True, False]
    assert toasts == [] and BaseOpenAi._models_without_tools == set(), "its next turn has its tools again"


def test_it_is_asked_no_third_time(toasts):
    again = refused(CALLED_ANYWAY, GROQ, "tool_use_failed")
    openai, sent = provider(again, again, url=GROQ)
    assert openai.ask(messages=[], model="m", tools=TOOLS, tool_choice="none") is None
    assert len(sent) == 2 and toasts[0].startswith("Groq sent")


def test_a_tool_call_that_was_allowed_but_broken_is_not_asked_again():
    openai, sent = provider(refused("Failed to call a function", GROQ, "tool_use_failed"), url=GROQ)
    assert openai.ask(messages=[], model="m", tools=TOOLS) is None
    assert len(sent) == 1


@pytest.mark.parametrize(("url", "name"), [
    ("https://api.openai.com/v1/", "OpenAI"), ("https://eu.api.openai.com/v1/", "OpenAI"), (GROQ, "Groq"),
    ("https://openrouter.ai/api/v1", "OpenRouter"), (LOCAL, None), ("https://api.openai.com.example.org/v1", None), (None, None),
])
def test_the_server_is_called_by_its_name(url, name):
    assert server_name(url) == name


def test_a_refusal_of_the_users_own_server_does_not_blame_openai(toasts):
    openai, _ = provider(refused("messages: field required"))
    openai.ask(messages=[], model="m")
    assert toasts[0] == "Your AI server sent the following error code 400 (invalid_request_error)"
    assert not any("OpenAI" in text for text in toasts)
