"""Path of Exile 2 trade for the Wingman: three tools (trade search with the
vendor view of immersive mode, price check, vendor search string), what the
overlay or the vendor view shows in the prompt, a line about each purchase
and HUD messages.

All the work happens in Core's PoE2 service (`self.wingman.poe2`); this skill
only gives the model a way in, tells it what is on screen and shows events on
the HUD.
"""

import re
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from api.enums import SpeechPriority
from api.interface import SettingsConfig, SkillConfig
from services.skill_local_ai import SamplingPreset
from skills.skill_base import Skill, tool

if TYPE_CHECKING:
    from wingmen.wingman_context import WingmanContext

HUD_SECONDS = 12
SEARCH_PANEL = "PoE2 search"
PURCHASE_PROMPT = Path(__file__).parent / "purchase_prompt.md"
SHORTHAND_PROMPT = Path(__file__).parent / "shorthand_prompt.md"
REGEX_TITLE = "Vendor search"
PASTE_HINT = "paste with Ctrl/⌘+V into the vendor search"
_CLOSE = re.compile(r"^\s*(please\s+)?(close|hide|exit|leave|shut)\b(\s+(it|that|this|the|vendor|view|window|shop|please))*\s*[.!]?\s*$", re.I)
LINE_CHARS = 300
MAX_NOTES = 5


def _price(amount, currency) -> str:
    if amount is None:
        return "no listed price"
    amount = int(amount) if float(amount).is_integer() else round(amount, 1)
    return f"{amount} {currency or ''}".strip()


def _short(item) -> str:
    """"Rune Loop Prismatic Ring, 2 divine" for the vendor list."""
    name = f"{item.name} {item.type_line}".strip()
    return f"{name}, {_price(item.price_amount, item.price_currency)}"


def _vendor_text(page) -> str:
    """One line about the vendor view's page for the model."""
    if not page.items:
        return f"The vendor view shows no listings for {page.summary}."
    first = page.page * page.page_size + 1
    last = first + len(page.items) - 1
    items = "; ".join(f"{n}. {_short(item)}" for n, item in enumerate(page.items, start=1))
    more = " More pages." if page.has_next else " Last page."
    return f"Vendor view, listings {first}-{last} of {page.total} for {page.summary}: {items}.{more}"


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
        """The tools, the active character in one line, plus what the overlay
        shows while it is open on the results (about 250 tokens at most)."""
        prompt = await super().get_prompt()
        if not prompt:
            tools = self.get_tools_description()
            prompt = f"Available tools:\n{tools}" if tools else ""
        try:
            line = self.wingman.poe2.character_line
        except Exception as error:  # the prompt must not fail over it
            self.log.warning(f"No character line: {error}", server_only=True)
            line = ""
        if line:
            prompt = f"{prompt}\n\n{line}" if prompt else line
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
            '"boots 30 ms 50ex". The results open in the overlay, or in immersive mode the best five in the vendor view. '
            "Set refine=true when the user talks about the results already on screen "
            '("most life first", "cheaper", "life is a must", "without mana", "add cold res 30", '
            '"under 2 div", "any price"; in the vendor view also "next five", "show me more", "previous", '
            '"back to the first ones", "close"): that changes the current search instead of starting a new one. '
            'Set view="vendor" when the user wants immersive mode (vendor view), view="overlay" to leave it; '
            "the request may then be empty."
        )
    )
    async def search_trade(self, request: str, refine: bool = False, view: Optional[str] = None) -> str:
        """
        Search the Path of Exile 2 trade site, or change the search on screen.

        Args:
            request: The search, or the change to the current search, in English trade shorthand.
            refine: True to change the search on screen (sorting, price cap, importance, stats added or removed, pages of the vendor view).
            view: "vendor" switches immersive mode on (results in the vendor view), "overlay" switches it off. Leave empty otherwise.
        """
        poe2 = self.wingman.poe2
        said = ""
        if view in ("vendor", "overlay"):
            on = view == "vendor"
            if on != poe2.immersive:
                poe2.set_immersive(on)
            said = (
                "Immersive mode on: searches show the best five instant buyouts in the vendor view. "
                if on
                else "Immersive mode off: searches show in the overlay. "
            )
            if not (request or "").strip():
                return said.strip()
        try:
            if poe2.immersive and refine:
                if _CLOSE.match(request or ""):
                    poe2.close_vendor()
                    return said + "Closed the vendor view."
                page = await poe2.turn_vendor_page(request)
                if page is not None:
                    return said + _vendor_text(page)
            if refine:
                found = await poe2.refine(request, show=True)
            else:
                found = await poe2.search(request, show=True)
        except Exception as error:
            return said + f"Trade search failed: {error}"
        await self.wingman.hud.add_info(SEARCH_PANEL, found.search or request, duration=300)
        if found.vendor is not None:
            text = said + _vendor_text(found.vendor)
            if found.unrecognized:
                text += " Not understood: " + ", ".join(found.unrecognized[:5]) + "."
            return text
        lines = [f"{found.total} listings in {found.league} for {found.search}, sorted {found.sort}."]
        if found.best:
            lines.append(f"First: {found.best}.")
        if found.cheapest and found.cheapest != found.best:
            lines.append(f"Cheapest shown: {found.cheapest}.")
        if found.unrecognized:
            lines.append("Not understood: " + ", ".join(found.unrecognized[:5]) + ".")
        return said + " ".join(lines)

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

    @tool(
        description=(
            "Make a search string for the Path of Exile 2 vendor window (also works in the stash) that lights up "
            "the items the user wants, and copy it for the user to paste. Write the request as English shorthand: "
            '"boots movement speed 30 fire res life", "rare ring ilvl 65", "2 sockets body armour", '
            '"what my build wants", "my build on gloves". Never types into the game.'
        )
    )
    async def vendor_regex(self, request: str) -> str:
        """
        Make and copy a search string for the vendor window's search field.

        Args:
            request: What the vendor should show, in English shorthand, or "what my build wants".
        """
        poe2 = self.wingman.poe2
        result, failure = None, None
        try:
            result = await poe2.vendor_regex(request, copy=False)
        except Exception as error:
            failure = error
        if result is None or result.unrecognized:
            # The support model fills the gaps: other languages, loose wording.
            better = await self._shorthand(request)
            if better and better.lower() != request.lower():
                try:
                    retry = await poe2.vendor_regex(better, copy=False)
                    if result is None or len(retry.unrecognized) < len(result.unrecognized):
                        result = retry
                except Exception as error:
                    failure = failure or error
        if result is None:
            return f"No vendor search: {failure}"
        try:
            await poe2.copy_to_clipboard(result.regex)
        except Exception as error:
            return f"Made a vendor search but could not copy it ({error}): {result.regex}"
        await self.wingman.hud.show_message(
            REGEX_TITLE, f"`{result.regex}`\n\n{PASTE_HINT}", duration=HUD_SECONDS * 2
        )
        labels = ", ".join(p.label for p in result.parts[:8])
        text = (
            f"Copied a vendor search ({result.length}/{result.limit} characters) for: {labels}. "
            "The user pastes it with Ctrl/Cmd+V into the vendor's search field."
        )
        if result.dropped:
            text += " Left out: " + ", ".join(result.dropped[:5]) + "."
        if result.unrecognized:
            text += " Not understood: " + ", ".join(result.unrecognized[:5]) + "."
        return text

    async def _shorthand(self, request: str) -> str:
        """The support model rewrites a request the parser didn't fully get
        as shorthand. "" without a support model."""
        if not self.wingman.local_ai.available:
            return ""
        prompt = SHORTHAND_PROMPT.read_text(encoding="utf-8").format(request=request)
        try:
            line = await self.wingman.local_ai.generate(prompt, preset=SamplingPreset.PRECISE)
        except Exception as error:  # the first answer stands
            self.log.warning(f"No shorthand: {error}", server_only=True)
            return ""
        return line.strip().strip('"').splitlines()[0].strip() if line and line.strip() else ""
