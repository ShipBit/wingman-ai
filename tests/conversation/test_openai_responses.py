"""Several OpenAI models take tools in the Responses API only. A wingman with
one of them failed on almost every message. These go there now; the rest of
Core, and every other model and server, keeps Chat Completions.

The answers are written after OpenAI's documentation and go through the real
OpenAI client, only the network is replaced."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

import providers.open_ai as open_ai_module
import providers.open_ai_responses as responses_module
from providers.open_ai import BaseOpenAi, OpenAi, OpenAiLlm
from providers.open_ai_responses import is_openai_server, needs_responses_api
from services.context_budget import ContextOverflowError

OPENAI = "https://api.openai.com/v1"
TOOL = {
    "type": "function",
    "function": {
        "name": "execute_command",
        "description": "Runs a command",
        "parameters": {
            "type": "object",
            "properties": {"command_name": {"type": "string"}},
            "required": ["command_name"],
        },
    },
}
REASONING = {
    "type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "gAAAA-secret",
}


def text(words, **more):
    return {
        "type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": words, "annotations": []}], **more,
    }


def call(call_id, command):
    return {
        "type": "function_call", "id": f"fc_{call_id}", "call_id": call_id,
        "name": "execute_command", "arguments": json.dumps({"command_name": command}),
        "status": "completed",
    }


def response(*output, **more):
    return {
        "id": "resp_1", "object": "response", "created_at": 1798372800,
        "model": "gpt-6.2-sol", "status": "completed", "error": None,
        "incomplete_details": None, "output": list(output), "tools": [],
        "tool_choice": "auto", "parallel_tool_calls": True,
        "usage": {
            "input_tokens": 120, "input_tokens_details": {"cached_tokens": 100},
            "output_tokens": 30, "output_tokens_details": {"reasoning_tokens": 12},
            "total_tokens": 150,
        },
        **more,
    }


CHAT_ANSWER = {
    "id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "m",
    "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "hi"}}
    ],
}


@pytest.fixture(autouse=True)
def toasts(monkeypatch):
    shown = []
    printr = SimpleNamespace(
        print=lambda text, **k: shown.append(text), toast_error=shown.append
    )
    monkeypatch.setattr(BaseOpenAi, "_models_without_tools", set())
    monkeypatch.setattr(open_ai_module, "printr", printr)
    monkeypatch.setattr(responses_module, "printr", printr)
    return shown


class Server:
    """Answers with ``answers`` one after the other and keeps the requests."""

    def __init__(self, *answers, model="gpt-6.2-sol", base_url=OPENAI):
        self.answers = list(answers)
        self.requests = []
        openai = OpenAi(api_key="sk-test", base_url=base_url)
        openai.client = OpenAI(
            api_key="sk-test", base_url=base_url, max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(self._answer)),
        )
        self.config = SimpleNamespace(openai=SimpleNamespace(conversation_model=model))
        self.llm = OpenAiLlm(openai, self.config)

    def _answer(self, request):
        self.requests.append((request.url.path, json.loads(request.content)))
        answer = self.answers.pop(0)
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        return httpx.Response(status, json=body)

    def ask(self, messages, tools=None, tool_choice="auto"):
        return asyncio.run(self.llm.ask(messages, tools, tool_choice))

    @property
    def sent(self):
        return self.requests[-1][1]


# ───────────────── Which way ───────────────── #


@pytest.mark.parametrize(
    "model",
    [
        "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra",
        "gpt-6-astra", "gpt-5.5-pro", "gpt-5.4-pro-2026-03-05", "gpt-5.3-codex", "gpt-7",
    ],
)
def test_models_that_need_the_responses_api(model):
    assert needs_responses_api(model)


@pytest.mark.parametrize(
    "model",
    [
        "gpt-6-sol", "gpt-6-luna", "gpt-6-luna-2026-09-22", "gpt-5.6-sol", "gpt-5.5",
        "gpt-5.4-mini", "gpt-4.1-mini", "gpt-4o", "gpt-oss-120b", "ft:gpt-4.1:acme::1",
        "openai/gpt-6.2-sol", "llama3", "", None,
    ],
)
def test_models_that_stay_with_chat_completions(model):
    assert not needs_responses_api(model)


def test_only_openai_itself_counts_as_openai():
    assert is_openai_server("https://api.openai.com/v1/")
    assert is_openai_server("https://eu.api.openai.com/v1/")
    assert not is_openai_server("http://localhost:11434/v1/")
    assert not is_openai_server("https://api.openai.com.example.org/v1/")
    assert not is_openai_server("https://notapi.openai.com/v1/")


@pytest.mark.parametrize(
    "model, base_url",
    [("gpt-5.5", OPENAI), ("gpt-6-luna", OPENAI), ("gpt-6.2-sol", "http://localhost:1234/v1")],
)
def test_everything_else_sends_what_it_always_sent(model, base_url):
    server = Server(CHAT_ANSWER, model=model, base_url=base_url)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

    assert server.ask(messages, [TOOL]).choices[0].message.content == "hi"
    [(path, sent)] = server.requests
    assert path == "/v1/chat/completions"
    assert (sent["messages"], sent["tools"], sent["tool_choice"]) == (messages, [TOOL], "auto")
    assert "store" not in sent and "input" not in sent


# ───────────────── The request ───────────────── #


def test_the_request_stores_nothing_and_carries_the_tools():
    server = Server(response(text("Hello.")))
    server.ask(
        [{"role": "system", "content": "You are ATC."}, {"role": "user", "content": "Hi"}],
        [TOOL], "none",
    )

    [(path, sent)] = server.requests
    assert path == "/v1/responses"
    assert sent == {
        "model": "gpt-6.2-sol",
        "store": False,
        "reasoning": {"effort": "low"},
        "input": [
            {"role": "developer", "content": "You are ATC."},
            {"role": "user", "content": "Hi"},
        ],
        "tools": [{**TOOL["function"], "type": "function", "strict": False}],
        "tool_choice": "none",
    }


def test_without_tools_none_are_sent():
    server = Server(response(text("Hello.")))
    server.ask([{"role": "user", "content": "Hi"}])
    assert "tools" not in server.sent and "tool_choice" not in server.sent


@pytest.mark.parametrize(
    "model, reasoning",
    [
        ("gpt-6.3-astra", {"effort": "low"}),
        ("gpt-6.1-terra", {"effort": "none"}),
        ("gpt-5.5-pro", None),
    ],
)
def test_the_model_thinks_as_little_as_it_allows(model, reasoning):
    server = Server(response(text("Hello.")), model=model)
    server.ask([{"role": "user", "content": "Hi"}])
    assert server.sent.get("reasoning") == reasoning


def test_images_reach_the_model():
    server = Server(response(text("A ship.")))
    picture = "data:image/png;base64,AAAA"
    server.ask(
        [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": picture, "detail": "high"}},
                    {"type": "text", "text": "What is this?"},
                ],
            }
        ]
    )
    assert server.sent["input"][0]["content"] == [
        {"type": "input_image", "image_url": picture, "detail": "high"},
        {"type": "input_text", "text": "What is this?"},
    ]


# ───────────────── Tool calls and history ───────────────── #


def test_a_whole_turn_with_two_tool_calls():
    preamble = text("On it.", phase="commentary")
    output = [REASONING, preamble, call("call_a", "Gear"), call("call_b", "Lights")]
    server = Server(response(*output), response(text("Gear down, lights on.")))
    history = [{"role": "user", "content": "Gear and lights"}]

    completion = server.ask(history, [TOOL])
    [choice] = completion.choices
    assert choice.finish_reason == "tool_calls"
    assert choice.message.content == "On it."
    assert [(c.id, json.loads(c.function.arguments)) for c in choice.message.tool_calls] == [
        ("call_a", {"command_name": "Gear"}),
        ("call_b", {"command_name": "Lights"}),
    ]
    assert completion.usage.prompt_tokens == 120
    assert completion.usage.prompt_tokens_details.cached_tokens == 100
    assert completion.usage.completion_tokens == 30

    history += [
        choice.message,
        {"role": "tool", "tool_call_id": "call_a", "name": "execute_command", "content": "OK"},
        {"role": "tool", "tool_call_id": "call_b", "name": "execute_command", "content": "OK"},
    ]
    answer = server.ask(history, [TOOL])
    assert answer.choices[0].message.content == "Gear down, lights on."
    assert answer.choices[0].message.tool_calls is None

    sent = server.sent["input"]
    assert sent[1:3] == [REASONING, preamble]
    assert [(i["type"], i["call_id"]) for i in sent[3:]] == [
        ("function_call", "call_a"), ("function_call", "call_b"),
        ("function_call_output", "call_a"), ("function_call_output", "call_b"),
    ]
    assert sent[-1]["output"] == "OK"


def test_the_reasoning_stays_out_of_the_history():
    """The history goes to whatever provider the user picks next."""
    server = Server(response(REASONING, call("call_a", "Gear")))
    message = server.ask([{"role": "user", "content": "Gear"}], [TOOL]).choices[0].message
    assert "secret" not in message.model_dump_json()


def test_a_call_core_corrected_goes_back_corrected():
    server = Server(response(REASONING, call("call_a", "Gear")), response(text("Done.")))
    message = server.ask([{"role": "user", "content": "Gear"}], [TOOL]).choices[0].message
    message.tool_calls[0].function.arguments = '{"command_name": "Landing Gear"}'

    server.ask([message, {"role": "tool", "tool_call_id": "call_a", "content": "OK"}], [TOOL])
    assert server.sent["input"][1]["arguments"] == '{"command_name": "Landing Gear"}'


def test_calls_the_model_never_made_need_no_reasoning():
    """An instant command is written into the history as a call by Core, and
    after a restart or another model nothing is remembered."""
    server = Server(response(text("Done.")))
    server.ask(
        [
            {"role": "user", "content": "Gear"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_x", "type": "function",
                        "function": {"name": "execute_command", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_x", "content": "OK"},
            {"role": "assistant", "content": "Gear is down."},
        ]
    )
    assert server.sent["input"][1:] == [
        {"type": "function_call", "call_id": "call_x", "name": "execute_command", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_x", "output": "OK"},
        {"role": "assistant", "content": "Gear is down."},
    ]


def test_a_shortened_history_leaves_its_reasoning_behind():
    server = Server(response(REASONING, call("call_a", "Gear")), response(text("Hi.")))
    server.ask([{"role": "user", "content": "Gear"}], [TOOL])
    server.ask([{"role": "user", "content": "Hello"}], [TOOL])
    assert server.sent["input"] == [{"role": "user", "content": "Hello"}]


def test_only_so_much_is_remembered(monkeypatch):
    monkeypatch.setattr(responses_module, "_MAX_REMEMBERED", 2)
    server = Server(*(response(REASONING, call(f"call_{i}", "Gear")) for i in range(3)))
    for _ in range(3):
        server.ask([{"role": "user", "content": "Gear"}], [TOOL])
    assert list(server.llm._responses._outputs) == ["call_1", "call_2"]


# ───────────────── When it goes wrong ───────────────── #


def refused(message, status=400):
    return status, {"error": {"message": message, "type": "invalid_request_error"}}


def test_a_refused_request_is_told_like_before(toasts):
    assert Server(refused("Unknown parameter")).ask([{"role": "user", "content": "Hi"}]) is None
    assert any("Unknown parameter" in toast for toast in toasts)


@pytest.mark.parametrize(
    "answer",
    [
        refused("Your input exceeds the context window of this model."),
        response(
            status="failed",
            error={"code": "invalid_prompt", "message": "Input exceeds the context window."},
        ),
    ],
)
def test_a_request_that_is_too_long_lets_the_wingman_shorten_it(answer):
    with pytest.raises(ContextOverflowError):
        Server(answer).ask([{"role": "user", "content": "Hi"}])


def test_an_answer_that_failed_says_why(toasts):
    failed = response(
        status="failed", error={"code": "server_error", "message": "The model is overloaded."}
    )
    assert Server(failed).ask([{"role": "user", "content": "Hi"}]) is None
    assert toasts == ["OpenAI: The model is overloaded."]


def test_an_answer_cut_off_while_thinking_has_no_choice():
    """`actual_llm_call` tells the user about an answer without choices."""
    cut = response(
        REASONING, status="incomplete", incomplete_details={"reason": "max_output_tokens"}
    )
    assert Server(cut).ask([{"role": "user", "content": "Hi"}]).choices == []


def test_a_refusal_is_spoken():
    refusal = {**text(""), "content": [{"type": "refusal", "refusal": "I can't help with that."}]}
    completion = Server(response(refusal)).ask([{"role": "user", "content": "Hi"}])
    assert completion.choices[0].message.content == "I can't help with that."
