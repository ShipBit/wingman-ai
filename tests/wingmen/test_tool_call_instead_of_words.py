"""An instant command has run and the model is asked for words. Groq refuses the answer of a model that calls the
command again: the model is asked once more, and the command must not run a second time, whatever comes back."""

from types import SimpleNamespace

import httpx
import pytest
from openai import BadRequestError

from providers.open_ai import OpenAi
from tests.wingmen.conftest import execute

URL = "https://api.groq.com/openai/v1/"


@pytest.mark.parametrize("second", ["words", "the call again", "refused again"])
def test_the_command_runs_once(turn, second):
    turn.command("Flight Ready", {"keyboard": {"hotkey": "n"}}, instant_activation=["flight ready"])
    if second == "words":
        turn.model("Ready for flight.")
    elif second == "the call again":
        turn.model("Ready for flight.", execute("Flight Ready"))
    requests = []

    def create(**request):
        requests.append(request)
        if len(requests) == 1 or second == "refused again":
            response = httpx.Response(400, request=httpx.Request("POST", URL))
            raise BadRequestError("Tool choice is none, but model called a tool", response=response,
                                  body={"message": "Tool choice is none, but model called a tool", "code": "tool_use_failed"})
        return turn._answers.pop(0)

    openai = OpenAi.__new__(OpenAi)
    openai.client = SimpleNamespace(base_url=URL, chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    async def ask(messages, tools=None, tool_choice="auto"):
        return openai.ask(messages=messages, model="m", tools=tools, tool_choice=tool_choice)

    turn.wingman.llm = SimpleNamespace(ask=ask)
    turn.run("Flight ready")

    assert [event for event in turn.events if event[0] == "press"] == [("press", "n")]
    assert len(requests) == 2 and "tools" in requests[0] and "tools" not in requests[1]
    assert turn.said == ([] if second == "refused again" else ["Ready for flight."])
