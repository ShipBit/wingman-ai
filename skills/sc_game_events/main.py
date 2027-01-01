"""Star Citizen Events: the Wingman reacts to what happens in the game.

This skill is also the example for reading the game from a skill. Core reads
Star Citizen's Game.log (services/sc_gamelog) and the game's own telemetry
stream (services/sc_telemetry), and every skill gets their events through
`self.wingman.sc_gamelog` and `self.wingman.sc_telemetry`:

    self._subscription = self.wingman.sc_gamelog.on("*", self._on_event)
    self._telemetry = self.wingman.sc_telemetry.on("*", self._on_telemetry)
    ...
    self._subscription.unsubscribe()    # in unload(), both

The log knows missions, places, zones and trades; the telemetry knows the
ship and the pilot's body. Where both see the same moment (a purchase, a
boarding, a quantum arrival) the user picks which one speaks (telemetry.py),
so it is said once. Both go into one queue: what comes within a few seconds
becomes one line, and one limit counts the lines of both.

Which events are worth a word, and how often, decides the policy Mallachi wrote
for the SC Log Reader skill (notifications.py), with its settings: one switch
per type of event, under one master per category. The line itself comes from the
support model, in character and in the user's language, and is shown in the
chat and the HUD, spoken and kept in the conversation.
"""

import asyncio
import random
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from api.enums import SpeechPriority
from api.interface import SettingsConfig, SkillConfig
from services.skill_local_ai import SamplingPreset
from skills.sc_game_events.notifications import (
    _CATEGORIES,
    _TEMPLATES,
    NOTIFICATION_OPTIONS,
    NotificationPolicy,
    _literal,
    detail_for,
    enabled_notification_events,
    report_text,
)
from skills.sc_game_events import telemetry
from skills.skill_base import Skill, tool

if TYPE_CHECKING:
    from wingmen.wingman_context import WingmanContext

# The masters are `react_<category>`, as the 3.2.5 migration saved them, and the
# switches per type `react_<type>`. The policy calls both `notify_...`, the
# names they had in SC Log Reader.
SWITCHES = tuple(_CATEGORIES) + tuple(
    option.removeprefix("notify_") for option in NOTIFICATION_OPTIONS
)
PROMPT_FILE = Path(__file__).parent / "reaction_prompt.md"
REACTION_CHARS = 300
RECENT_LINES = 5
# Events that happen many times in every session: zones, quantum steps, the
# hangar, the login. Each group gets one spoken line per "routine_gap_minutes"
# (2 to 20, default 5); one hour of play had 20 lines about armistice zones and
# monitored space alone.
# Entering and leaving alternate every few minutes, so REPEAT_SECONDS below,
# which only stops the same report, lets them all through. Missions, money,
# injuries and warnings are not in here and always count.
ROUTINE_GROUPS = {
    "armistice_zone": "zone",
    "restricted_area": "zone",
    "entered_monitored_space": "zone",
    "exited_monitored_space": "zone",
    "jurisdiction_change": "zone",
    # Arriving at and leaving a place are not paced: a few per session, and
    # the reason to have the skill on. Paced with the quantum steps, a trip
    # (route, takeoff, jump, arrival) kept only its first line.
    "qt_arrived": "quantum",
    "quantum_route_set": "quantum",
    "quantum_calibration_started": "quantum",
    "quantum_calibration_complete": "quantum",
    "hangar_ready": "hangar",
    "hangar_queue": "hangar",
    "ship_entered": "hangar",
    "ship_exited": "hangar",
    "user_login": "session",
    "session_start": "session",
    "join_pu": "session",
}
ROUTINE_GAP_MINUTES = (2, 5, 20)
"""Minimum, default and maximum of the "routine_gap_minutes" setting. Keep
them in step with its slider in default_config.yaml; these only catch a value
saved outside the slider's range."""
FOLD_SECONDS = 15.0
"""A report from while the Wingman was busy is still worth a word this long.
Arriving somewhere logs zone, jurisdiction and arrival within seconds."""
REPEAT_SECONDS = 90.0
"""The same report is not said again this soon: zones flicker in and out."""
MAX_REPORTS = 4
LOG_WAITS_S = 3.0
"""A log event the telemetry may report as well (telemetry.TELEMETRY_FIRST) waits this long for it."""
SAME_MOMENT_S = 10.0
"""Log and telemetry on one topic this close together tell the same moment."""
MAX_WAITING = 16
LEAD_EVENTS = frozenset({
    "location_arrived", "location_departed", "location_changed", "qt_arrived", "jump_finished",
    "mission_accepted", "mission_complete", "mission_failed",
    "injury", "incapacitated", "player_down", "player_died", "health_low", "under_fire",
})
"""What a line is about when several reports wait: where the user now is, a
mission's turn, danger to life. They go first and the prompt calls the first
report the news; a standing warning took the line of an arrival (2026-11-28)."""
ONCE_PER_SHIP = frozenset({"engines_damaged"})
"""A fault that stays until repaired. Its warning light goes out in a quantum
jump and comes back after it, so the game showed it again after every jump."""
SEALED_IN_SHIP = frozenset({"not_breathable"})
"""About the air outside: not news from a ship's seat (it fired flying out of
a pressurised hangar)."""
_now = time.monotonic  # The skill's clock; tests replace it, never asyncio's.
LINK_ANGLE = "Link it to where the user is or what the user is flying."
# Each line gets one of these. Without it the persona finds one move (the same
# joke, the same opening) and makes it on every event.
ANGLES = (
    "Just report it, plainly, in your own words. No joke.",
    "Say how you feel about it, in your own voice.",
    LINK_ANGLE,
    "Make a dry remark, if your character would.",
    # Shortened, "the jump has started" came out as "Quantum drive spooling."
    "Keep it very short, a few words over the comms, but keep what the report says.",
)


Emote = Literal[
    "agree", "angry", "at_ease", "attention", "blah", "bored", "burp", "cheer", "chicken", "clap", "come", "cry",
    "disagree", "failure", "flex", "flirt", "gasp", "gloat", "greet", "laugh", "launch", "point", "rude", "salute",
    "sit", "smell", "threaten", "wave", "whistle",
]
"""The gestures the game plays when asked (session on LIVE 5.0, 2026-12-20). It accepts dance, sleep, taunt, wait
and bow as well and does nothing."""

RECENT_TELEMETRY = 8
RECENT_EVENTS = 10
"""Lines in the status tool's latest events: short, every tool answer is paid for."""


def _utc(when: datetime | None) -> datetime:
    """For sorting log and telemetry events together; an event without a time goes last."""
    if when is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _opening(line: str, words: int = 4) -> str:
    return " ".join(line.split()[:words])


class ScGameEvents(Skill):
    def __init__(
        self, config: SkillConfig, settings: SettingsConfig, wingman: "WingmanContext"
    ) -> None:
        super().__init__(config=config, settings=settings, wingman=wingman)
        if not wingman.sc_telemetry.released:
            # A build without telemetry can never send a game action: the model and the tool switches do not get it.
            self._decorated_tools.pop("star_citizen_emote", None)
        self._last_said = ""
        """What the user said last, for the emote: it is played only when they said the word."""
        self._subscription = None
        self._telemetry = None
        self._telemetry_offered: dict[str, float] = {}
        """When each telemetry event was last put in the queue, for its cooldown."""
        self._unknown_telemetry: set[str] = set()
        self._telemetry_recent: deque[tuple[datetime, str]] = deque(maxlen=RECENT_TELEMETRY)
        """The latest telemetry events with their report, for the status tool:
        the telemetry service keeps none, and unlike the log's they would be
        gone once the moment has passed."""
        self._telemetry_kept: dict[str, float] = {}
        self._policy: NotificationPolicy | None = None
        self._events: frozenset[str] = frozenset()
        self._reaction: asyncio.Task | None = None
        self._unanswered = 0
        """Reactions since the user last said something."""
        self._recent_lines: deque[str] = deque(maxlen=RECENT_LINES)
        self._angle = ""
        self._waiting: list[tuple[float, str, str | None, bool]] = []
        """Reports not said yet, with the time they came, their routine group
        and whether they lead (LEAD_EVENTS)."""
        self._told_for_ship: dict[str, str] = {}
        """ONCE_PER_SHIP events and the ship they were last said for."""
        self._telling: dict[str, tuple[str, str]] = {}
        """Queued ONCE_PER_SHIP reports with their event and ship: told only once said."""
        self._said_at: dict[str, float] = {}
        self._topic_from: dict[str, tuple[str, float]] = {}
        """Which source spoke last on a topic both know (telemetry.TELEMETRY_FIRST), and when."""
        self._log_waits: set[asyncio.TimerHandle] = set()
        self._routine_spoken: dict[str, float] = {}
        """When each routine group was last spoken about."""
        self._unnoted: list[str] = []
        """Said since the user last spoke; goes into the history as a note
        right before the user's next message."""

    # --- settings, read fresh -------------------------------------------------

    def _enabled_events(self) -> frozenset[str]:
        settings = {}
        for switch in SWITCHES:
            value = self.retrieve_custom_property_value(f"react_{switch}", [])
            if value is not None:  # A missing switch counts as on.
                settings[f"notify_{switch}"] = bool(value)
        events = enabled_notification_events(settings)
        for topic, (_, log_events, _) in telemetry.SOURCES.items():
            if self._source(topic) == telemetry.TELEMETRY and topic not in telemetry.TELEMETRY_FIRST:
                events -= log_events
        return events

    def _enabled_telemetry(self) -> frozenset[str]:
        enabled: set[str] = set()
        for switch, (master, events) in telemetry.SWITCHES.items():
            if self._switch(master) and self._switch(switch):
                enabled.update(events)
        for topic, (_, _, telemetry_events) in telemetry.SOURCES.items():
            if self._source(topic) == telemetry.LOG:
                enabled -= telemetry_events
        return frozenset(enabled)

    def _switch(self, name: str) -> bool:
        value = self.retrieve_custom_property_value(f"react_{name}", [])
        return True if value is None else bool(value)  # A missing switch counts as on.

    def _source(self, topic: str) -> str:
        """Which source speaks for a moment both see. The one picked speaks
        only while it can; otherwise the other one does. The telemetry can
        only while the game answers on it: switched on is not enough, the
        game may run with Game Telemetry disabled, and then the log would stay silent too."""
        default, _, _ = telemetry.SOURCES[topic]
        chosen = self.retrieve_custom_property_value(topic, [])
        if chosen not in (telemetry.LOG, telemetry.TELEMETRY):
            chosen = default
        if chosen == telemetry.TELEMETRY and not self.wingman.sc_telemetry.answering:
            return telemetry.LOG
        if chosen == telemetry.LOG and not self.wingman.sc_gamelog.available and self.wingman.sc_telemetry.answering:
            return telemetry.TELEMETRY
        return chosen

    def _speaks(self) -> bool:
        """False: nothing is said on an event; the status tool is the only
        way the Wingman learns of the game (a missing switch counts as on)."""
        value = self.retrieve_custom_property_value("speak_about_events", [])
        return True if value is None else bool(value)

    def _max_unanswered(self) -> int:
        """0 means no limit."""
        value = self.retrieve_custom_property_value("max_unanswered", [])
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 10

    def _routine_gap(self) -> float:
        """Seconds between two lines about the same routine group."""
        low, default, high = ROUTINE_GAP_MINUTES
        try:
            minutes = float(self.retrieve_custom_property_value("routine_gap_minutes", []))
        except (TypeError, ValueError):
            minutes = default
        return 60 * min(high, max(low, minutes))

    def _remember(self) -> bool:
        return bool(self.retrieve_custom_property_value("remember_reactions", []))

    def _show_in_hud(self) -> bool:
        return bool(self.retrieve_custom_property_value("show_in_hud", []))

    # --- lifecycle --------------------------------------------------------------

    async def prepare(self) -> None:
        await super().prepare()
        self._subscription = self.wingman.sc_gamelog.on("*", self._on_event)
        self._telemetry = self.wingman.sc_telemetry.on("*", self._on_telemetry)

    async def unload(self) -> None:
        if self._subscription:
            self._subscription.unsubscribe()
            self._subscription = None
        if self._telemetry:
            self._telemetry.unsubscribe()
            self._telemetry = None
        for wait in self._log_waits:
            wait.cancel()
        self._log_waits.clear()
        if self._reaction and not self._reaction.done():
            self._reaction.cancel()
        await super().unload()

    async def on_add_user_message(self, message: str) -> None:
        self._last_said = message if isinstance(message, str) else ""
        self._unanswered = 0
        # Called before the user's message is added, so the note lands in
        # front of it. Kept out of the history as the Wingman's own lines:
        # the model then appended event lines to its next answers, once word
        # for word.
        lines, self._unnoted = self._unnoted, []
        if lines and self._remember():
            await self.wingman.conversation.add_note(
                "while the user was quiet you said this about the game on your own, "
                "do not say it again: " + " / ".join(lines)
            )

    # --- reacting ---------------------------------------------------------------

    def _on_event(self, event) -> None:
        if event.type in ("shop_buy", "shop_sell") and event.status == "requested":
            return  # React once, to the confirmed trade with its name and amount.
        if event.type == "location_change":
            # An unresolved place code is a gap in the name table, not news:
            # spoken, it became "navigation module locked onto an unmapped
            # region" six times in one evening. The status tool still shows it.
            return
        if not self._speaks():
            return  # The log reader keeps the event for the status tool.
        topic = telemetry.TOPIC_OF.get(event.type)
        if topic and event.type in self._enabled_events() and self._telemetry_speaks_on(topic):
            loop = asyncio.get_running_loop()
            arrived = _now()

            def say() -> None:
                self._log_waits.discard(wait)
                if not self._just_said(topic, telemetry.TELEMETRY, arrived):
                    self._say_log_event(event)

            wait = loop.call_later(LOG_WAITS_S, say)
            self._log_waits.add(wait)
            return
        self._say_log_event(event)

    def _telemetry_speaks_on(self, topic: str) -> bool:
        return self._source(topic) == telemetry.TELEMETRY and bool(telemetry.SOURCES[topic][2] & self._enabled_telemetry())

    def _just_said(self, topic: str, source: str, moment: float) -> bool:
        """Whether this source spoke on the topic around that moment."""
        last = self._topic_from.get(topic)
        return bool(last and last[0] == source and abs(last[1] - moment) <= SAME_MOMENT_S)

    def _say_log_event(self, event) -> None:
        events = self._enabled_events()
        if not events:
            return
        group = ROUTINE_GROUPS.get(event.type)
        if group and _now() - self._routine_spoken.get(group, float("-inf")) < self._routine_gap():
            return
        if self._policy is None or events != self._events:
            # The policy remembers what it said; a new selection starts fresh.
            self._policy = NotificationPolicy(enabled_events=events)
            self._events = events
        now = _now()
        self._policy.offer(
            {
                "event_type": event.type,
                "status": event.status,
                "data": dict(event.data),
                "amount_auec": event.data.get("amount_auec"),
                "environment": event.environment,
                "generation": event.environment,
            },
            now=now,
            catching_up=event.catching_up,
        )
        self._said_at = {r: t for r, t in self._said_at.items() if now - t < REPEAT_SECONDS}
        reports = []
        for message in self._policy.flush(now=now):
            if message["text"] in self._said_at:
                # Still flickering: stays quiet until it settles for a while.
                self._said_at[message["text"]] = now
            else:
                reports.append(message["text"])
        if not reports:
            return
        if topic := telemetry.TOPIC_OF.get(event.type):
            self._topic_from[topic] = (telemetry.LOG, now)
        self._queue(reports, group, now, lead=event.type in LEAD_EVENTS)

    def _on_telemetry(self, event) -> None:
        """A telemetry event: one switch per event, a cooldown per event (it
        comes as often as the game shows it: 'under fire' every few seconds in
        a fight), and the routine pacing for what comes on every flight."""
        now = _now()
        self._keep_telemetry(event, now)
        if event.type == "took_off":
            self._forget_repaired()
        enabled = self._switch(event.group) if event.type.startswith("field.") else event.type in self._enabled_telemetry()
        if not self._speaks() or not enabled:
            return
        offered = self._telemetry_offered.get(event.type)
        if offered is not None and now - offered < event.cooldown_s:
            return
        group = telemetry.ROUTINE_GROUPS.get(event.type)
        if group and now - self._routine_spoken.get(group, float("-inf")) < self._routine_gap():
            return
        if not self._worth_saying_aboard(event.type):
            return
        if topic := telemetry.TOPIC_OF.get(event.type):
            if self._just_said(topic, telemetry.LOG, now):
                return  # The log waited and then told this moment.
            self._topic_from[topic] = (telemetry.TELEMETRY, now)
        self._telemetry_offered[event.type] = now
        if not event.type.startswith("field.") and event.type not in telemetry.REPORTS and event.type not in self._unknown_telemetry:
            # A newer Core: its own wording ("The pilot ...") until the table knows the event.
            self._unknown_telemetry.add(event.type)
            self.log.warning(f"Telemetry event without a report of its own: {event.type}", server_only=True)
        text = telemetry.report(event)
        if event.type in ONCE_PER_SHIP and (ship := self._ship_key()):
            self._telling[text] = (event.type, ship)
        self._queue([text], group, now, lead=event.type in LEAD_EVENTS)

    def _keep_telemetry(self, event, now: float) -> None:
        """For the status tool, whatever the switches say; once per cooldown,
        or a fight would fill the list with 'taking hits'."""
        kept = self._telemetry_kept.get(event.type)
        if kept is not None and now - kept < event.cooldown_s:
            return
        self._telemetry_kept[event.type] = now
        self._telemetry_recent.append((datetime.now(timezone.utc), telemetry.report(event)))

    def _worth_saying_aboard(self, event_type: str) -> bool:
        """False for the outside air while the user sits in a ship, and for a
        standing fault this ship was already reported with. Without a ship in
        the telemetry both are said as before."""
        if event_type not in ONCE_PER_SHIP and event_type not in SEALED_IN_SHIP:
            return True
        if not self._vehicle():
            return True
        if event_type in SEALED_IN_SHIP:
            return False
        return self._told_for_ship.get(event_type) != self._ship_key()

    def _vehicle(self) -> dict | None:
        source = self.wingman.sc_telemetry
        return ((source.state() if source.available else None) or {}).get("vehicle")

    def _ship_key(self) -> str:
        vehicle = self._vehicle() or {}
        return str(vehicle.get("name") or vehicle.get("class_name") or "")

    def _forget_repaired(self) -> None:
        """Taking off with the engine light out: the engines were repaired, so
        new damage on this ship is news again. Only at take-off, never around a
        jump, where the light goes out and comes back by itself."""
        vehicle = self._vehicle()
        if not vehicle or (vehicle.get("lights") or {}).get("thr") == "minor_on":
            return
        if not (vehicle.get("power") or {}).get("powerplants"):
            return  # Dark ship, dark lights: says nothing about the engines.
        if self._told_for_ship.get("engines_damaged") == self._ship_key():
            del self._told_for_ship["engines_damaged"]

    def _queue(self, reports: list[str], group: str | None, now: float, lead: bool = False) -> None:
        self._waiting = (self._waiting + [(now, r, group, lead) for r in reports])[-MAX_WAITING:]
        # One reaction at a time and never over the Wingman's voice. What comes
        # meanwhile waits and goes into the next line while it is still fresh:
        # an arrival logs zone, jurisdiction and place within seconds, and a
        # fight shows shields, hits and a lock at once.
        if self._reaction and not self._reaction.done():
            return
        self._reaction = asyncio.create_task(self._react_to_waiting())

    def _take_fresh(self) -> tuple[list[str], set[str]]:
        """The reports still worth a word, and the routine groups among them."""
        now = _now()
        gap = self._routine_gap()
        fresh = [
            (r, g, lead)
            for t, r, g, lead in self._waiting
            if now - t < FOLD_SECONDS
            # Its group was said while this one waited: a login logs the
            # session start and the login a second apart, and the second came
            # while the first line was still being written.
            and not (g and now - self._routine_spoken.get(g, float("-inf")) < gap)
        ]
        self._waiting.clear()
        fresh.sort(key=lambda item: not item[2])  # Stable: the news first, the rest as it came.
        reports = list(dict.fromkeys(r for r, _, _ in fresh))[:MAX_REPORTS]
        groups = {g for r, g, _ in fresh if g and r in reports}
        return reports, groups

    def _should_wait(self) -> bool:
        """A voice is playing, or the user is talking to a wingman: holding a
        push-to-talk key, just heard, or a turn runs. A line over a held key
        ends up in the user's own transcript. Radio chatter does not count:
        an event talks over it."""
        return (
            self.wingman.audio.is_playing_at_least(SpeechPriority.EVENT)
            or self.wingman.conversation.user_busy
        )

    async def _react_to_waiting(self) -> None:
        while self._waiting:
            while self._should_wait() and any(
                _now() - t < FOLD_SECONDS for t, _, _, _ in self._waiting
            ):
                await asyncio.sleep(0.25)
            reports, groups = self._take_fresh()
            if not reports:
                return
            limit = self._max_unanswered()
            if limit and self._unanswered >= limit:
                return
            await self._react(reports, groups)

    async def _react(self, reports: list[str], groups: set[str] = frozenset()) -> bool:
        """Say one line about the reports. True when it was said."""
        try:
            line = await self._phrase(reports)
            if not line:
                return False
            if self._should_wait():
                # The user started talking, or a wingman did, while the line
                # was written. Said afterwards it would be late and in the way.
                return False
            # Only what is said counts, and is not said again soon.
            now = _now()
            self._unanswered += 1
            for report in reports:
                self._said_at[report] = now
                if told := self._telling.pop(report, None):
                    self._told_for_ship[told[0]] = told[1]
            for group in groups:
                self._routine_spoken[group] = now
            self._recent_lines.append(line)
            self._unnoted = (self._unnoted + [line])[-RECENT_LINES:]
            # The report next to the line, so a log review can tell what a
            # wrong line was written from without guessing.
            self.log.info("Reaction from: " + " | ".join(reports), server_only=True)
            await self.wingman.conversation.show(
                line, skill_name=self.config.display_name
            )
            if self._show_in_hud():
                await self.wingman.hud.show_message(
                    self.wingman.name, line, duration=15
                )
            # Waits again if an answer started meanwhile, and is said after it.
            await self.wingman.tts.speak(line, priority=SpeechPriority.EVENT)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as error:  # The model may be down; the game goes on.
            self.log.warning(f"No reaction: {error}", server_only=True)
            return False

    async def _phrase(self, reports: list[str]) -> str:
        language = self.wingman.language.name
        self._angle = random.choice([a for a in ANGLES if a != self._angle])
        system = PROMPT_FILE.read_text(encoding="utf-8").format(
            name=self.wingman.name,
            # Whole: the client already holds it to 2048 tokens.
            backstory=self.wingman.config.prompts.backstory or "",
            language=language,
        )
        parts = []
        where = self._whereabouts()
        # Only for this angle: given every time, the place and the ship end up
        # in every line.
        state = self.wingman.sc_gamelog.state() if self._angle == LINK_ANGLE else None
        if state:
            parts.append("Situation:\n" + self._situation(state, ship_known=where is not None, live=self._live_place()))
        # Always, unlike the situation: without it every line assumed a ship.
        now_line = " ".join(part for part in (where, self._player_line()) if part)
        if now_line:
            parts.append("Now: " + now_line)
        if self._recent_lines:
            # Only how each line started: whole lines fed stale facts back
            # ("Powerplant dead" a minute after the power was back on).
            parts.append(
                "Openings of your last lines, do not start like them:\n"
                + "\n".join(f"- {_opening(line)}" for line in self._recent_lines)
            )
        parts.append("Report:\n" + "\n".join(f"- {report}" for report in reports))
        # Repeating the language right before the answer keeps a small model
        # from falling back to English (measured for the filler lines).
        # The angle goes right before the answer, not into the system prompt: a
        # long backstory with its own "always end with a jab" rules outweighs it
        # there, and a system prompt that stays the same can be cached.
        text = "\n\n".join(parts) + f"\n\nThis time: {self._angle}\nYour sentence, in {language}:"
        if self.wingman.local_ai.available:
            line = await self.wingman.local_ai.generate(
                text, system=system, preset=SamplingPreset.CREATIVE
            )
        else:
            line = await self.wingman.ai.generate(text, system=system)
        return line.strip().strip('"').strip()[:REACTION_CHARS]

    def _player_line(self) -> str | None:
        """Mode, situation and activity as Core detects them, from the live telemetry; None without it."""
        source = self.wingman.sc_telemetry
        if not source.available or not source.answering:
            return None
        return telemetry.player_line(source.situation(), time.time())

    def _whereabouts(self) -> str | None:
        """On foot or aboard, from the live telemetry; None without it."""
        source = self.wingman.sc_telemetry
        if not source.available or not source.answering:
            return None
        return telemetry.whereabouts(source.state())

    def _live_place(self) -> dict | None:
        """Where the user is, from the live telemetry; None without it."""
        source = self.wingman.sc_telemetry
        if not source.available or not source.answering:
            return None
        return telemetry.live_place(source.state())

    @classmethod
    def _situation(cls, state: dict, ship_known: bool = False, live: dict | None = None) -> str:
        """The overview without the timestamp and the mission count: where the
        pilot is, the ship, zones, injuries. Without the player's name (the
        model used it, and even called the user by its own name) and, when
        the telemetry knows, without the log's ship, which stays set after
        leaving it."""
        dropped = ("Active missions", "Player:") + (("Aboard:",) if ship_known else ())
        lines = cls._overview(state, live).splitlines()[1:]
        return "\n".join(line for line in lines if not line.startswith(dropped))

    # --- answering questions ------------------------------------------------------

    @tool(
        description=(
            "Star Citizen right now. From the game log: where the pilot is, "
            "zones and injuries (overview), the active missions, the latest "
            "events (recent_events: check it before saying what just happened). From the live telemetry: the ship the pilot sits in "
            "(speed, altitude, power, shields, warnings, weapons, fuel) or the "
            "pilot (health, injuries, hunger, thirst, oxygen, wallet), or how the game runs "
            "(performance: frame rate, video memory, ping, packet loss, server frame rate, shard). Every answer starts "
            "with what the user is doing right now (on foot, in a ship, a turret "
            "or a ground vehicle, in a fight, dead, ...). Report its values, "
            "never estimate them."
        )
    )
    async def star_citizen_status(
        self,
        topic: Literal["overview", "missions", "recent_events", "ship", "pilot", "performance"] = "overview",
    ) -> str:
        """Args:
        topic: overview, missions or recent_events (game log), ship, pilot or performance (telemetry).
        """
        now = self._player_line()
        answer = self._status_answer(topic)
        # On every answer, so the Wingman knows what the user is doing whatever it asked for.
        return f"Now: {now}\n{answer}" if now else answer

    def _status_answer(self, topic: str) -> str:
        if topic in ("ship", "pilot", "performance"):
            return self._telemetry_answer(topic)
        log = self.wingman.sc_gamelog
        if not log.available:
            return "The Star Citizen log reader is switched off in the settings."
        if topic == "recent_events":
            return self._recent_events()
        state = log.state()
        if state is None:
            return "Nothing from Star Citizen yet. The game has not written a log this session."
        if topic == "missions":
            missions = self._missions(state)
            source = self.wingman.sc_telemetry
            if source.available and source.live:
                tracked = source.tracked_contract() or {}
                # Pending: the game moved on to a new revision whose details have not come yet. The old objective
                # is not the current one anymore.
                details = {} if tracked.get("pending") else tracked.get("details") or {}
                if title := _literal(details.get("title")):
                    missions += f"\nTracked in game: {title}."
                if objective := _literal(details.get("current_objective", {}).get("text")):
                    missions += f"\nCurrent objective: {objective}."
            return missions
        return self._overview(state, self._live_place())

    @tool(
        description=(
            'Makes the pilot\'s character do a gesture on foot. ONLY when the pilot says the word "emote" and '
            'names the gesture, as in "emote wave" or "Emote lachen". Never for a feeling, a joke or anything '
            "said without that word."
        )
    )
    async def star_citizen_emote(self, emote: Emote) -> str:
        """Args:
        emote: The gesture the pilot named.
        """
        # The description asks for the word, and a model still played "laugh" for "I laughed so hard" (measured
        # 2026-12-21, one of four models). "emot" also covers "emotes" and what a transcript makes of the word.
        if "emot" not in self._last_said.lower():
            return 'Not played: the pilot did not say "emote". Answer what they said instead.'
        source = self.wingman.sc_telemetry
        status = await source.trigger("emote_" + emote.replace("_", ""))
        if status == "OK":
            return f"The pilot's character does it: {emote.replace('_', ' ')}."
        return f"It did not run: {source.reason(status)}."

    def _telemetry_answer(self, topic: str) -> str:
        source = self.wingman.sc_telemetry
        if not source.released:
            return "Live values of the ship and the pilot are not available. Use the overview instead."
        if not source.available:
            return "Star Citizen telemetry is switched off in the settings."
        if topic == "performance":
            # Also in the menus and while loading, where there is no ship and no pilot to tell of.
            trends = source.performance(60)
            if trends["state"] == "no_game":
                return telemetry.not_live(source.status.state.value)
            return telemetry.performance_summary(trends) or telemetry.PERFORMANCE_OFF
        state = source.state()
        if state is None:
            return telemetry.not_live(source.status.state.value)
        log = self.wingman.sc_gamelog
        log_state = log.state() if log.available else None
        if topic == "pilot":
            return telemetry.player_summary(state, log_state)
        return telemetry.ship_summary(state, _literal((log_state or {}).get("ship") or ""))

    # Everything below comes from the game log, so it goes through _literal
    # (bounded, no markup) like the reactions do.

    @staticmethod
    def _overview(state: dict, live: dict | None = None) -> str:
        """`live`: the telemetry's place. It wins: the log names a place only at certain moments
        and keeps it after the user left."""
        lines = [f"As last logged ({state.get('last_source_timestamp') or 'time unknown'}):"]
        if state.get("player_name"):
            lines.append(f"Player: {_literal(state['player_name'])}")
        place = _literal(state.get("location_name"))
        if live:
            lines.append(live["line"])
        elif place:
            where = {"departed": "Left", "unknown": "Last seen at"}.get(state.get("location_status"), "At")
            # "Upper Platform (Stanton)" came out as "exited the Stanton", and the
            # Stanton then flew in every line: name the system as a system.
            system = f", in the {_literal(state['system'])} system" if state.get("system") else ""
            lines.append(f"{where}: {place}{system}")
        elif state.get("system"):
            lines.append(f"In the {_literal(state['system'])} system")
        if state.get("aboard_ship") and state.get("ship"):
            lines.append(f"Aboard: {_literal(state['ship'])}")
        zones = [
            label
            for key, label in (
                ("armistice", "armistice zone"),
                ("restricted", "restricted area"),
                ("monitored", "monitored space"),
            )
            if state.get(key)
        ]
        if zones:
            lines.append("In: " + ", ".join(zones))
        jurisdiction = live["jurisdiction"] if live else _literal(state.get("jurisdiction"))
        if jurisdiction:
            lines.append(f"Jurisdiction: {jurisdiction}")
        injuries = state.get("injuries") or {}
        if injuries:
            lines.append(f"Injuries: {telemetry.injury_list(injuries)}")
        lines.append(f"Active missions: {len(state.get('active_missions') or {})}")
        return "\n".join(lines)

    @staticmethod
    def _missions(state: dict) -> str:
        missions = list((state.get("active_missions") or {}).values())
        if not missions:
            return "No active missions in the log. The log only knows missions accepted this session."
        lines = []
        for mission in missions[:10]:
            objectives = mission.get("objectives") or (
                [mission["objective"]] if mission.get("objective") else []
            )
            shown = "; ".join(_literal(o) for o in objectives[:6])
            if len(objectives) > 6:
                shown += f"; (and {len(objectives) - 6} more)"
            lines.append(f"- {_literal(mission.get('name')) or 'Unnamed'}" + (f": {shown}" if shown else ""))
        more = f"\n(and {len(missions) - 10} more)" if len(missions) > 10 else ""
        return "Active missions:\n" + "\n".join(lines) + more

    def _recent_events(self) -> str:
        log = self.wingman.sc_gamelog
        events = [e for e in (log.recent(30) if log.available else []) if e.type in _TEMPLATES][:8]
        entries: list[tuple[datetime | None, str]] = list(self._telemetry_recent)
        for event in events:
            # Not spoken: the main model gets the raw place code too.
            detail = detail_for(event.type, dict(event.data), spoken=False)
            entries.append((event.time, report_text(_TEMPLATES[event.type][1], detail)))
        if not entries:
            return "No recent events from Star Citizen."
        entries.sort(key=lambda entry: _utc(entry[0]), reverse=True)
        lines = [f"- {when.strftime('%H:%M') if when else '?'} {text}" for when, text in entries[:RECENT_EVENTS]]
        return "Latest events, newest first (UTC):\n" + "\n".join(lines)
