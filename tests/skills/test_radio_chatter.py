"""Radio chatter when the model writes broken JSON: what is complete is spoken,
and only an answer with nothing usable in it is asked for again, once."""

import asyncio
from types import SimpleNamespace

import pytest

from skills.radio_chatter.main import RadioChatter, read_messages

ALPHA = '{"user": "Alpha", "content": "Say \\"hi\\" {over}"}'
BRAVO = '{"user": "Bravo", "content": "Copy."}'
BOTH = ["Alpha", "Bravo"]


@pytest.mark.parametrize(
    "answer, speakers",
    [
        (f"[\n  {ALPHA},\n  {BRAVO}\n]", BOTH),
        (f"[\n  {ALPHA}\n  {BRAVO}\n]", BOTH),
        (f"[\n  {ALPHA},\n  {BRAVO}\n}}", BOTH),
        (f"[\n  {ALPHA},\n  {BRAVO}", BOTH),
        (f"[\n  {ALPHA},\n  {BRAVO[:-1]}\n]", ["Alpha"]),
        (f"```json\n[{ALPHA}, {BRAVO}]\n```", BOTH),
        (f'{{"messages": [{ALPHA}, {BRAVO}]}}', BOTH),
        (f'[{{"user": "Alpha"}}, {BRAVO}]', ["Bravo"]),
        ("Sure! Here is a dialog: Pilot: Hello.", []),
    ],
    ids=[
        "valid", "no comma", "wrong last bracket", "no last bracket", "last message not closed",
        "code fence", "wrapped", "message without text", "no JSON",
    ],
)
def test_complete_messages_are_kept(answer, speakers):
    assert [message["user"] for message in read_messages(answer)] == speakers


class Log:
    def __init__(self):
        self.lines = []

    def warning(self, message, server_only=False):
        self.lines.append(("warning", server_only))

    def error(self, message, server_only=False):
        self.lines.append(("error", server_only))


def chatter(answers):
    """The skill with a model that gives these answers, and what it does with them."""
    skill = object.__new__(RadioChatter)
    skill.run_id, skill.radio_status, skill.loaded = 1, True, True
    skill.retrieve_custom_property_value = lambda prop, errors: None
    skill.log = Log()
    skill.asked = 0
    skill.voices_wanted = False

    async def generate(prompt, system=None, auto_shorten=False):
        skill.asked += 1
        return answers[skill.asked - 1]

    async def no_voices(voices):
        skill.voices_wanted = True
        return []

    skill._drop_missing_voices = no_voices
    skill._get_voices = lambda: []
    skill.wingman = SimpleNamespace(
        ai=SimpleNamespace(generate=generate),
        language=SimpleNamespace(name="English"),
    )
    asyncio.run(skill._generate_chatter(1))
    return skill


def test_nothing_usable_is_asked_for_once_more():
    skill = chatter(["Pilot: Hello.", f"[{ALPHA}]"])
    assert (skill.asked, skill.voices_wanted, skill.log.lines) == (2, True, [])


def test_twice_nothing_usable_waits_for_the_next_round():
    """A warning in the log only: the user can do nothing about it."""
    skill = chatter(["Pilot: Hello.", "Pilot: Hello."])
    assert (skill.asked, skill.voices_wanted, skill.log.lines) == (2, False, [("warning", True)])
