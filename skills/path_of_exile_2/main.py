"""Path of Exile 2 trade for the Wingman: two tools, what the overlay shows in
the prompt, a line about each purchase and HUD messages.

All the work happens in Core's PoE2 service (`self.wingman.poe2`); this skill
only gives the model a way in, tells it what is on screen and shows events on
the HUD.
"""

from pathlib import Path
from typing import TYPE_CHECKING

from api.enums import SpeechPriority
from api.interface import SettingsConfig, SkillConfig
from services.skill_local_ai import SamplingPreset
from skills.skill_base import Skill, tool

if TYPE_CHECKING:
    from wingmen.wingman_context import WingmanContext

HUD_SECONDS = 12
SEARCH_PANEL = "PoE2 search"
PURCHASE_PROMPT = Path(__file__).parent / "purchase_prompt.md"
LINE_CHARS = 300
MAX_NOTES = 5


def _price(amount, currency) -> str:
    if amount is None:
        return "no listed price"
    amount = int(amount) if float(amount).is_integer() else round(amount, 1)
    return f"{amount} {currency or ''}".strip()


def _describe(item) -> str:
    """"Rune Loop Prismatic Ring for 2 divine"."""
    name = f"{item.name} {item.type_line}".strip()
    if item.price_amount is None:
        return name
    return f"{name} for {_price(item.price_amount, item.price_currency)}"


class PathOfExile2(Skill):
    def __init__(
        self, config: SkillConfig, settings: SettingsConfig, wingman: "WingmanContext"
    ) -> None:
        super().__init__(config=config, settings=settings, wingman=wingman)
        self._subscriptions = []
        self._unnoted: list[str] = []
        """Purchases (and what was said about them) for the conversation."""

    async def prepare(self) -> None:
        await super().prepare()
        self._subscriptions = [
            self.wingman.poe2.on("live_hit", self._on_live_hit),
            self.wingman.poe2.on("trade_whisper", self._on_whisper),
            self.wingman.poe2.on("purchase", self._on_purchase),
        ]

    async def unload(self) -> None:
        for subscription in self._subscriptions:
            subscription.unsubscribe()
        self._subscriptions = []
        await self.wingman.hud.remove_info(SEARCH_PANEL)
        await super().unload()

    def _switch(self, name: str) -> bool:
        value = self.retrieve_custom_property_value(name, [])
        return True if value is None else bool(value)

    # --- prompt -------------------------------------------------------------------

    async def get_prompt(self) -> str | None:
        """The tools, plus what the overlay shows while it is open on the
        results (about 250 tokens at most)."""
        prompt = await super().get_prompt()
        if not prompt:
            tools = self.get_tools_description()
            prompt = f"Available tools:\n{tools}" if tools else ""
        screen = None
        if self.wingman.poe2.available:
            try:
                screen = self.wingman.poe2.screen_context()
            except Exception as error:  # the prompt must not fail over it
                self.log.warning(f"No overlay context: {error}", server_only=True)
        if screen:
            prompt = f"{prompt}\n\n{screen}" if prompt else screen
        return prompt or None

    # --- purchases ------------------------------------------------------------------

    async def on_add_user_message(self, message: str) -> None:
        # Before the user's message is added, so the note lands in front of it.
        notes, self._unnoted = self._unnoted, []
        if notes:
            await self.wingman.conversation.add_note(" / ".join(notes))

    async def _on_purchase(self, event) -> None:
        purchase = event.data
        item = purchase.item
        name = f"{item.name} {item.type_line}".strip()
        price = _price(purchase.price_amount, purchase.price_currency)
        facts = f"Item: {name}\nPrice: {price}"
        if purchase.search_summary:
            facts += f"\nFound with the search: {purchase.search_summary}"
        line = ""
        if self._switch("react_to_purchases"):
            line = await self._phrase(facts)
        note = f"in Path of Exile 2 the user just bought {name} for {price} on the trade site"
        if line:
            note += f"; you said about it: {line}"
        self._unnoted = (self._unnoted + [note])[-MAX_NOTES:]
        if not line:
            return
        await self.wingman.conversation.show(line, skill_name=self.config.display_name)
        await self.wingman.tts.speak(line, priority=SpeechPriority.EVENT)

    async def _phrase(self, facts: str) -> str:
        """One short line in character, in the user's language. "" when no
        model answers."""
        language = self.wingman.language.name
        system = PURCHASE_PROMPT.read_text(encoding="utf-8").format(
            name=self.wingman.name,
            backstory=self.wingman.config.prompts.backstory or "",
            language=language,
        )
        text = f"Purchase:\n{facts}\n\nYour sentence, in {language}:"
        try:
            if self.wingman.local_ai.available:
                line = await self.wingman.local_ai.generate(
                    text, system=system, preset=SamplingPreset.CREATIVE
                )
            else:
                line = await self.wingman.ai.generate(text, system=system)
        except Exception as error:  # the model may be down; the purchase stands
            self.log.warning(f"No line about the purchase: {error}", server_only=True)
            return ""
        return line.strip().strip('"').strip()[:LINE_CHARS]

    # --- HUD ----------------------------------------------------------------------

    async def _on_live_hit(self, event) -> None:
        if not self._switch("hud_live_hits"):
            return
        hit = event.data
        await self.wingman.hud.show_message(
            f"Live: {hit.search_name}", _describe(hit.item), duration=HUD_SECONDS
        )

    async def _on_whisper(self, event) -> None:
        whisper = event.data
        if not whisper.incoming or not self._switch("hud_whispers"):
            return
        await self.wingman.hud.show_message(
            f"Buy request from {whisper.name}", whisper.message, duration=HUD_SECONDS
        )

    # --- tools --------------------------------------------------------------------

    @tool(
        description=(
            "Search the Path of Exile 2 trade site. Write the request as English trade "
            "shorthand: slot or base or unique name, stats with minimums, price, level. "
            'Examples: "ring life 80 res 60 2 div", "2h sword ias double phys lvl52 sort by dps", '
            '"boots 30 ms 50ex". The results open in the overlay. '
            "Set refine=true when the user talks about the results already on screen "
            '("most life first", "cheaper", "life is a must", "without mana", "add cold res 30", '
            '"under 2 div", "any price"): that changes the current search instead of starting a new one.'
        )
    )
    async def search_trade(self, request: str, refine: bool = False) -> str:
        """
        Search the Path of Exile 2 trade site, or change the search on screen.

        Args:
            request: The search, or the change to the current search, in English trade shorthand.
            refine: True to change the search on screen (sorting, price cap, importance, stats added or removed).
        """
        try:
            if refine:
                found = await self.wingman.poe2.refine(request, show=True)
            else:
                found = await self.wingman.poe2.search(request, show=True)
        except Exception as error:
            return f"Trade search failed: {error}"
        lines = [f"{found.total} listings in {found.league} for {found.search}, sorted {found.sort}."]
        if found.best:
            lines.append(f"First: {found.best}.")
        if found.cheapest and found.cheapest != found.best:
            lines.append(f"Cheapest shown: {found.cheapest}.")
        if found.unrecognized:
            lines.append("Not understood: " + ", ".join(found.unrecognized[:5]) + ".")
        await self.wingman.hud.add_info(SEARCH_PANEL, found.search or request, duration=300)
        return " ".join(lines)

    @tool(
        description=(
            "Check what the item the user last copied in Path of Exile 2 (Ctrl+C over "
            "the item) is worth: similar listings on the trade site and their price range."
        )
    )
    async def check_item_price(self) -> str:
        """Price range of similar listings for the last item copied in game."""
        if self.wingman.poe2.last_item is None:
            if not self.wingman.poe2.available:
                return (
                    "No copied item: switch Path of Exile 2 on in Wingman's PoE2 settings, "
                    "then copy the item in game with Ctrl+C."
                )
            return "No item copied yet. Hover the item in game and press Ctrl+C."
        try:
            check = await self.wingman.poe2.price_check()
        except Exception as error:
            return f"Price check failed: {error}"
        if check is None:
            return "No item copied yet."
        if not check.count:
            return f"No similar listings with a price for {check.item} ({check.total} found)."
        return (
            f"{check.item}: {check.count} similar listings, from {check.low} to {check.high}, "
            f"median {check.median}."
        )
