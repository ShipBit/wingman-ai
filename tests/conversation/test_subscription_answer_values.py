"""An answer counts even when the provider behind the gateway uses values that
OpenAI's own lists do not know. Only an answer without a message is an error."""

from types import SimpleNamespace

import pytest

import providers.wingman_subscription as subscription_module
from providers.wingman_subscription import WingmanSubscription


def _ask(monkeypatch, body: dict):
    response = SimpleNamespace(
        status_code=200,
        headers={},
        json=lambda: body,
        raise_for_status=lambda: None,
    )
    monkeypatch.setattr(
        subscription_module.backend_http, "post", lambda **kwargs: response
    )
    ws = WingmanSubscription.__new__(WingmanSubscription)
    ws.settings = SimpleNamespace(base_url="http://backend")
    ws.secret_keeper = SimpleNamespace(secrets={})
    ws.timeout = 1
    ws.wingman_name = "Computer"
    ws.printr = SimpleNamespace(print=lambda *args, **kwargs: None)
    return ws.ask(messages=[], deployment="google/gemini-3.5-flash-lite")


def _body(**changes) -> dict:
    body = {
        "id": "gen_1",
        "object": "chat.completion",
        "created": 1,
        "model": "google/gemini-3.5-flash-lite",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "execute_command",
                                "arguments": '{"command_name": "Shields On"}',
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "total_tokens": 12,
            "prompt_tokens_details": {"cached_tokens": 4},
        },
    }
    body.update(changes)
    return body


@pytest.mark.parametrize("known", [True, False])
def test_values_openai_does_not_know_keep_the_command(monkeypatch, known):
    body = _body() if known else _body(service_tier="standard")
    if not known:
        body["choices"][0]["finish_reason"] = "other"

    completion = _ask(monkeypatch, body)

    message = completion.choices[0].message
    assert message.tool_calls[0].function.name == "execute_command"
    assert "Shields On" in message.tool_calls[0].function.arguments
    assert completion.usage.prompt_tokens_details.cached_tokens == 4
    # The history sends the message back to the backend on the next request.
    assert message.dict()["tool_calls"][0]["id"] == "call_1"


@pytest.mark.parametrize("choices", [[], None, [{"index": 0}]])
def test_an_answer_without_a_message_is_still_an_error(monkeypatch, choices):
    with pytest.raises(ValueError):
        _ask(monkeypatch, _body(choices=choices))
