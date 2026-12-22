"""Shows the Stream Deck page that fits what the player is doing in Star Citizen.

Core says what the player is doing (`sc_telemetry.situation()`), the Stream Deck app's MCP server switches the page. No
AI is involved: nothing is said or added to the conversation, however long it runs. The chat shows one line per switch.

It only changes what the deck displays. It never presses a key: a telemetry event must not turn into gameplay.
"""

import asyncio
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
"""Doubles with every failure in a row, up to MAX_RETRY_SECONDS."""
MAX_RETRY_SECONDS = 120.0
SWITCH_SECONDS = 20.0
"""How long one switch may take. Core gives a callback 30 seconds."""
NEW_SESSION_SECONDS = 60.0
"""The game gone for this long is another session: the page is looked up again, even for the same situation."""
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
    """(profile id, page) for the best name, or None when nothing has one of them.

    `profiles` are one device's, each with its `layers`. A page of the profile on the deck and a profile with the name
    count first, for every name. Only then the pages of other profiles do: they may belong to another game."""
    current = [p for p in profiles if any(layer.get("is_visible") for layer in p["layers"])]
    for name in names:
        if found := _page_named(current, name):
            return found
        for profile in profiles:
            pages = [x for x in profile["layers"] if not x.get("is_folder") and not x.get("is_pinned")]
            if pages and _same(profile.get("name"), name):
                # The page the user picked in this profile, or its first one.
                return profile["id"], next((x for x in pages if x.get("is_visible")), pages[0])
    for name in names:
        if found := _page_named(profiles, name):
            return found
    return None


def _page_named(profiles: list[dict], name: str) -> Optional[tuple[str, dict]]:
    for profile in profiles:
        for layer in profile["layers"]:
            if _same(layer.get("name"), name):
                return profile["id"], layer
    return None


def _same(name: Optional[str], other: str) -> bool:
    return bool(name) and name.strip().casefold() == other.strip().casefold()


class StreamDeckPages(Skill):
    def __init__(self, config: SkillConfig, settings: SettingsConfig, wingman: "WingmanContext") -> None:
        super().__init__(config=config, settings=settings, wingman=wingman)
        self._subscription = None
        self._seen: tuple[str, ...] = ()
        self._shown: tuple[str, ...] = ()
        """What the deck was switched for last."""
        self._done: set[str] = set()
        """The devices already switched for a situation of which others still fail."""
        self._gone_at: Optional[float] = None
        self._retry_at = 0.0
        self._failures = 0
        self._generation: Optional[str] = None

    async def prepare(self) -> None:
        await super().prepare()
        if self._subscription is None:
            self._subscription = self.wingman.sc_telemetry.on_state(self._on_state, interval=CHECK_SECONDS)

    async def update_config(self, new_config: SkillConfig) -> None:
        # Comes with every save of the Wingman. Only another name is a reason to look for the page again.
        before = {p.id: p.value for p in self.config.custom_properties or []}
        await super().update_config(new_config)
        if before != {p.id: p.value for p in new_config.custom_properties or []}:
            self._forget()

    async def unload(self) -> None:
        if self._subscription is not None:
            self._subscription.unsubscribe()
            self._subscription = None
        await super().unload()

    def _forget(self) -> None:
        self._shown = ()
        self._done.clear()
        self._retry_at, self._failures = 0.0, 0

    async def _on_state(self, state: Optional[dict]) -> None:
        now = time.monotonic()
        if state is None:
            self._gone_at = now
            return
        if self._gone_at is not None and now - self._gone_at > NEW_SESSION_SECONDS:
            self._forget()
        self._gone_at = None
        operator_mode = (state.get("player") or {}).get("operator_mode") or ""
        wanted = wanted_pages(self.wingman.sc_telemetry.situation(), operator_mode)
        # Twice in a row: scrolling through the seat's modes passes the ones in between.
        settled, changed, self._seen = wanted == self._seen, wanted != self._seen, wanted
        if changed:
            self._done.clear()
            self._retry_at = 0.0
        if not wanted or not settled or wanted == self._shown or now < self._retry_at:
            return
        try:
            async with asyncio.timeout(SWITCH_SECONDS):
                await self._show(wanted)
        except Exception as e:  # pylint: disable=broad-except
            # Mostly the app is closed or its server off. A later try may work.
            self._retry_at = time.monotonic() + min(RETRY_SECONDS * 2**self._failures, MAX_RETRY_SECONDS)
            self._failures += 1
            if self._failures == 1:
                self.log.info(f"The Stream Deck page was not switched, trying again: {e!r}", server_only=True)
            return
        self._failures = 0
        self._done.clear()
        self._shown = wanted

    async def _show(self, wanted: tuple[str, ...]) -> None:
        """Switch every device. One that fails keeps no other from switching, and is the only one tried again."""
        errors: list = []
        names = [self.retrieve_custom_property_value(setting, errors) for setting in wanted]
        names = [name for name in names if name and name.strip()]
        if not names:
            return
        failed: Optional[Exception] = None
        for device in (await self._call("device_list"))["devices"]:
            if device["id"] in self._done:
                continue
            try:
                await self._show_on(device["id"], names)
                self._done.add(device["id"])
            except Exception as e:  # pylint: disable=broad-except
                failed = e
        if failed:
            raise failed

    async def _show_on(self, device: str, names: list[str]) -> None:
        profiles = (await self._call("profile_list", device_id=device))["profiles"]
        for profile in profiles:
            profile["layers"] = (await self._call("layer_list", profile_id=profile["id"]))["layers"]
        found = find_page(profiles, names)
        if found and not found[1].get("is_visible"):
            await self._call("profile_switch", profile_id=found[0], layer_id=found[1]["id"])
            self.log.info(f"Page: {found[1].get('name') or names[0]}")

    async def _call(self, tool: str, **arguments) -> dict:
        """One call to the Stream Deck app. Raises when it does not work out."""
        for _ in range(2):
            if self._generation is None:
                answer = await self.wingman.tools.call_server(SERVER, "generation_start", {"task_description": TASK})
                self._generation = self._parsed(answer)["generation_id"]
            answer = await self.wingman.tools.call_server(SERVER, tool, {**arguments, "generation_id": self._generation})
            if "unknown_generation_id" not in answer:
                break
            self._generation = None  # the app was started again
        return self._parsed(answer)

    @staticmethod
    def _parsed(answer: str) -> dict:
        try:
            return json.loads(answer)
        except ValueError:
            raise RuntimeError(answer[:200]) from None
