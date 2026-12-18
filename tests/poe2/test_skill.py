"""The PathOfExile2 skill's hooks with a fake Wingman: a line about a
purchase that the conversation remembers, and the overlay in the prompt."""

import asyncio
from types import SimpleNamespace

from api.enums import SpeechPriority
from api.interface import Poe2ItemView, Poe2Purchase
from skills.path_of_exile_2.main import PathOfExile2


class Log:
    def __init__(self):
        self.lines = []

    def warning(self, message, server_only=False):
        self.lines.append(message)


def _skill(screen=None, local=False):
    skill = object.__new__(PathOfExile2)
    skill._unnoted = []
    skill.log = Log()
    skill.retrieve_custom_property_value = lambda prop, errors: None
    skill.config = SimpleNamespace(prompt=None, display_name="Path of Exile 2 Trade")
    skill.get_tools_description = lambda: "search_trade: search"
    said, shown, notes, prompts = [], [], [], []

    async def generate(text, system=None, preset=None, **_):
        prompts.append((text, system))
        return '"Two divine for that ring? Worth every orb."'

    async def speak(text, priority=None):
        said.append((text, priority))

    async def show(text, skill_name=""):
        shown.append(text)

    async def add_note(text):
        notes.append(text)

    skill.wingman = SimpleNamespace(
        name="Trader",
        config=SimpleNamespace(prompts=SimpleNamespace(backstory="A gruff merchant.")),
        language=SimpleNamespace(name="German"),
        local_ai=SimpleNamespace(available=local, generate=generate),
        ai=SimpleNamespace(generate=generate),
        tts=SimpleNamespace(speak=speak),
        conversation=SimpleNamespace(show=show, add_note=add_note),
        poe2=SimpleNamespace(available=screen is not None, screen_context=lambda: screen),
    )
    return skill, said, shown, notes, prompts


def _purchase():
    item = Poe2ItemView(
        id="l1", name="Doom Grasp", type_line="Sapphire Ring", properties=[], sections=[],
        corrupted=False, price_amount=2, price_currency="divine", seller="x", online=True,
        instant_buyout=True,
    )  # fmt: skip
    return Poe2Purchase(
        at=1, item=item, price_amount=2, price_currency="divine", search_summary="Ring · total maximum Life 80+"
    )


def test_a_purchase_gets_a_line_and_a_note():
    skill, said, shown, notes, prompts = _skill(local=True)
    asyncio.run(skill._on_purchase(SimpleNamespace(data=_purchase())))
    line = "Two divine for that ring? Worth every orb."
    assert said == [(line, SpeechPriority.EVENT)] and shown == [line]
    text, system = prompts[0]
    assert "Doom Grasp Sapphire Ring" in text and "2 divine" in text and "German" in text
    assert "A gruff merchant." in system and system.rstrip().endswith("Write in German.")
    # The conversation hears of it before the user's next message.
    asyncio.run(skill.on_add_user_message("was it a good deal?"))
    assert len(notes) == 1 and "Doom Grasp Sapphire Ring for 2 divine" in notes[0] and line in notes[0]
    asyncio.run(skill.on_add_user_message("next"))
    assert len(notes) == 1


def test_the_overlay_goes_into_the_prompt_only_when_there():
    skill, *_ = _skill(screen=None)
    assert asyncio.run(skill.get_prompt()) == "Available tools:\nsearch_trade: search"
    skill, *_ = _skill(screen="The user has the overlay open")
    assert asyncio.run(skill.get_prompt()).endswith("\n\nThe user has the overlay open")
