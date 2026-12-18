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


class FakePoe2:
    """`self.wingman.poe2` for the tools: records calls, answers like Core."""

    def __init__(self, immersive=False):
        self.immersive = immersive
        self.calls = []
        self.copied = []
        self.page = SimpleNamespace(
            items=[_purchase().item], page=1, page_size=5, total=25, has_next=True, summary="Ring · Life 80+"
        )

    def set_immersive(self, on):
        self.calls.append(("immersive", on))
        self.immersive = on

    def close_vendor(self):
        self.calls.append(("close",))

    async def turn_vendor_page(self, text):
        self.calls.append(("page", text))
        return self.page if "next" in text else None

    async def refine(self, text, show=True):
        self.calls.append(("refine", text))
        return SimpleNamespace(
            total=25, league="Standard", search="Ring", sort="best match first", best=None, cheapest=None,
            unrecognized=[], vendor=self.page if self.immersive else None,
        )  # fmt: skip

    search = refine

    async def vendor_regex(self, text, copy=True):
        self.calls.append(("regex", text))
        unrecognized = ["schuhe"] if "schuhe" in text else []
        return SimpleNamespace(
            regex='"^\\+?[3-9]\\d.*vement speed$"', length=28, limit=250,
            parts=[SimpleNamespace(label="#% increased Movement Speed 30+")], dropped=[], unrecognized=unrecognized,
        )  # fmt: skip

    async def copy_to_clipboard(self, text):
        self.copied.append(text)


def _tool_skill(poe2, local=False):
    skill, *_ = _skill(local=local)
    shown_hud = []

    async def show_message(title, text, duration=10.0, color=None):
        shown_hud.append((title, text))

    async def add_info(*args, **kwargs):
        pass

    async def shorthand(text, system="", preset=None):
        return "boots ms 30"

    skill.wingman.poe2 = poe2
    skill.wingman.hud = SimpleNamespace(show_message=show_message, add_info=add_info)
    skill.wingman.local_ai = SimpleNamespace(available=local, generate=shorthand)
    return skill, shown_hud


def test_search_trade_switches_to_the_vendor_view_and_pages():
    poe2 = FakePoe2()
    skill, _ = _tool_skill(poe2)
    said = asyncio.run(skill.search_trade("", view="vendor"))
    assert poe2.immersive and said.startswith("Immersive mode on")
    said = asyncio.run(skill.search_trade("next five", refine=True))
    assert said.startswith("Vendor view, listings 6-6 of 25") and ("refine", "next five") not in poe2.calls
    said = asyncio.run(skill.search_trade("with cold res", refine=True))
    assert ("refine", "with cold res") in poe2.calls and "Doom Grasp Sapphire Ring, 2 divine" in said
    asyncio.run(skill.search_trade("close the vendor", refine=True))
    assert poe2.calls[-1] == ("close",)
    said = asyncio.run(skill.search_trade("", view="overlay"))
    assert not poe2.immersive and said.startswith("Immersive mode off")


def test_vendor_regex_copies_and_shows_how_to_paste():
    poe2 = FakePoe2()
    skill, hud = _tool_skill(poe2, local=True)
    said = asyncio.run(skill.vendor_regex("schuhe mit 30 ms"))
    # The support model rewrote what the parser did not get.
    assert ("regex", "boots ms 30") in poe2.calls
    assert poe2.copied == ['"^\\+?[3-9]\\d.*vement speed$"']
    title, text = hud[0]
    assert title == "Vendor search" and "paste with Ctrl/⌘+V into the vendor search" in text
    assert said.startswith("Copied a vendor search (28/250 characters)")
