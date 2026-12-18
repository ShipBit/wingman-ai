"""Path of Exile 2 trade for the Wingman: two tools and HUD messages.

All the work happens in Core's PoE2 service (`self.wingman.poe2`); this skill
only gives the model a way in and shows events on the HUD.
"""

from typing import TYPE_CHECKING

from api.interface import SettingsConfig, SkillConfig
from skills.skill_base import Skill, tool

if TYPE_CHECKING:
    from wingmen.wingman_context import WingmanContext

HUD_SECONDS = 12
SEARCH_PANEL = "PoE2 search"


def _describe(item) -> str:
    """"Rune Loop Prismatic Ring for 2 divine"."""
    name = f"{item.name} {item.type_line}".strip()
    if item.price_amount is None:
        return name
    amount = item.price_amount
    amount = int(amount) if float(amount).is_integer() else round(amount, 1)
    return f"{name} for {amount} {item.price_currency or ''}".strip()


class PathOfExile2(Skill):
    def __init__(
        self, config: SkillConfig, settings: SettingsConfig, wingman: "WingmanContext"
    ) -> None:
        super().__init__(config=config, settings=settings, wingman=wingman)
        self._subscriptions = []

    async def prepare(self) -> None:
        await super().prepare()
        self._subscriptions = [
            self.wingman.poe2.on("live_hit", self._on_live_hit),
            self.wingman.poe2.on("trade_whisper", self._on_whisper),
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
            '"boots 30 ms 50ex", "amulet spirit 30 ilvl 80". The results open in the overlay.'
        )
    )
    async def search_trade(self, request: str) -> str:
        """
        Search the Path of Exile 2 trade site.

        Args:
            request: The search in English trade shorthand.
        """
        try:
            found = await self.wingman.poe2.search(request, show=True)
        except Exception as error:
            return f"Trade search failed: {error}"
        lines = [f"{found.total} listings found in {found.league}."]
        if found.cheapest:
            lines.append(f"Cheapest shown: {found.cheapest}.")
        if found.best and found.best != found.cheapest:
            lines.append(f"First result: {found.best}.")
        if found.unrecognized:
            lines.append("Not understood: " + ", ".join(found.unrecognized[:5]) + ".")
        await self.wingman.hud.add_info(SEARCH_PANEL, request, duration=300)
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
