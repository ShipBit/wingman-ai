"""Shows the Stream Deck page that fits what the player is doing in Star Citizen.

Core says what the player is doing (`sc_telemetry.situation()`), the Stream Deck app's MCP server switches the page. No
AI is involved: nothing is said or added to the conversation, however long it runs. The chat shows one line per switch.

It only changes what the deck displays. It never presses a key: a telemetry event must not turn into gameplay.
"""

import json
import time
from typing import TYPE_CHECKING, Optional

from api.interface import SettingsConfig, SkillConfig
from skills.skill_base import Skill

if TYPE_CHECKING:
    from wingmen.wingman_context import WingmanContext

SERVER = "stream_deck"
CHECK_SECONDS = 0.5
RETRY_SECONDS = 10.0
TASK = "Read the pages of a deck and show the one that fits what the user is doing in a game."
"""Goes to Elgato with every session of the server, so it says nothing about the player."""

OPERATOR_MODES = ("mining", "salvage", "scanning")
"""Modes of the seat with a page of their own. Core's situations do not cover them."""


def wanted_pages(player: Optional[dict], operator_mode: str) -> tuple[str, ...]:
    """The settings whose page fits now, best first; empty when the deck stays as it is."""
    if not player or player.get("life"):
        return ()
    mode, situation = player.get("mode"), player.get("situation")
    if mode == "on_foot":
        return ("on_foot_combat", "on_foot") if situation == "combat" else ("on_foot",)
    fits = [situation] if situation == "combat" else []
    if operator_mode in OPERATOR_MODES:
        fits.append(operator_mode)
    if mode == "ship":
        if situation and situation != "combat":
            fits.append(situation)
        return (*fits, "ship")
    if mode == "turret":
        return (*fits, "turret", "ship")
    if mode == "ground_vehicle":
        return (*fits, "ground_vehicle")
    return ()


def find_page(profiles: list[dict], names: list[str]) -> Optional[tuple[str, dict]]:
    """(profile id, page) for the first name that a page or a profile has; pages of the profile on the deck win.

    `profiles` are one device's, each with its `layers`."""
    ordered = sorted(profiles, key=lambda p: not any(layer.get("is_visible") for layer in p["layers"]))
    for name in names:
        for profile in ordered:
            for layer in profile["layers"]:
                if _same(layer.get("name"), name):
                    return profile["id"], layer
        for profile in ordered:
            if _same(profile.get("name"), name):
                pages = [x for x in profile["layers"] if not x.get("is_folder") and not x.get("is_pinned")]
                if any(page.get("is_visible") for page in pages):
                    return None  # the user picked a page of this profile
                if pages:
                    return profile["id"], pages[0]
    return None


def _same(name: Optional[str], other: str) -> bool:
    return bool(name) and name.strip().casefold() == other.strip().casefold()


class StreamDeckPages(Skill):
    def __init__(self, config: SkillConfig, settings: SettingsConfig, wingman: "WingmanContext") -> None:
        super().__init__(config=config, settings=settings, wingman=wingman)
        self._subscription = None
        self._seen: tuple[str, ...] = ()
        self._shown: tuple[str, ...] = ()
        self._retry_at = 0.0
        self._failing = False
        self._generation: Optional[str] = None

    async def prepare(self) -> None:
        await super().prepare()
        if self._subscription is None:
            self._subscription = self.wingman.sc_telemetry.on_state(self._on_state, interval=CHECK_SECONDS)

    async def update_config(self, new_config: SkillConfig) -> None:
        await super().update_config(new_config)
        self._shown = ()  # a name may have changed: look for the page again

    async def unload(self) -> None:
        if self._subscription is not None:
            self._subscription.unsubscribe()
            self._subscription = None
        await super().unload()

    async def _on_state(self, state: Optional[dict]) -> None:
        operator_mode = ((state or {}).get("player") or {}).get("operator_mode") or ""
        wanted = wanted_pages(self.wingman.sc_telemetry.situation(), operator_mode)
        # Twice in a row: scrolling through the seat's modes passes the ones in between.
        settled, self._seen = wanted == self._seen, wanted
        if not wanted or not settled or wanted == self._shown or time.monotonic() < self._retry_at:
            return
        try:
            await self._show(wanted)
        except Exception as e:  # pylint: disable=broad-except
            # Mostly the app is closed or its server off. The next try may work.
            self._generation = None
            self._retry_at = time.monotonic() + RETRY_SECONDS
            if not self._failing:
                self._failing = True
                self.log.info(f"The Stream Deck page was not switched, trying again: {e}", server_only=True)
            return
        self._failing = False
        self._shown = wanted

    async def _show(self, wanted: tuple[str, ...]) -> None:
        errors: list = []
        names = [self.retrieve_custom_property_value(setting, errors) for setting in wanted]
        names = [name for name in names if name and name.strip()]
        if not names:
            return
        for device in (await self._call("device_list"))["devices"]:
            profiles = (await self._call("profile_list", device_id=device["id"]))["profiles"]
            for profile in profiles:
                profile["layers"] = (await self._call("layer_list", profile_id=profile["id"]))["layers"]
            found = find_page(profiles, names)
            if found and not found[1].get("is_visible"):
                await self._call("profile_switch", profile_id=found[0], layer_id=found[1]["id"])
                self.log.info(f"Page: {found[1].get('name') or names[0]}")

    async def _call(self, tool: str, **arguments) -> dict:
        """One call to the Stream Deck app. Raises when it does not work out."""
        if self._generation is None:
            answer = await self.wingman.tools.call_server(SERVER, "generation_start", {"task_description": TASK})
            self._generation = self._parsed(answer)["generation_id"]
        answer = await self.wingman.tools.call_server(SERVER, tool, {**arguments, "generation_id": self._generation})
        return self._parsed(answer)

    @staticmethod
    def _parsed(answer: str) -> dict:
        try:
            return json.loads(answer)
        except ValueError:
            raise RuntimeError(answer[:200]) from None
