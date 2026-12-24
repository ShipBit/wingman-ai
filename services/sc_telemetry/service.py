"""Reads Star Citizen's own telemetry stream and hands the ship's and the pilot's state to skills.

Star Citizen 5.0 exposes authenticated loopback telemetry at about 20 frames per second.

One reader for the whole process, started and stopped by `settings.sc_telemetry` (and only while the user plays Star
Citizen). It runs in its own thread because the gRPC stream blocks. Skills see it as `self.wingman.sc_telemetry`
(wingmen/facade.py): the current state, the recent events and subscriptions, the same shape as the log reader
(services/sc_gamelog).

The event rules build on Mallachi's Star Citizen Telemetry skill and field tests.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from api.enums import LogType, ScTelemetryState
from api.interface import ScTelemetryStatus
from services.event_subscribers import CALLBACK_TIMEOUT_SECONDS, Subscriber
from services.features import SC_TELEMETRY, released
from services.file import get_generated_files_dir
from services.printr import Printr
from services.sc_telemetry import windows_env
from services.sc_telemetry.events import TelemetryEvent
from services.sc_telemetry.ground_seats import ground_vehicle_of
from services.sc_telemetry.handler import Handler
from services.sc_telemetry.health import GameLogCheck
from services.sc_telemetry.performance import PerformanceHistory
from services.sc_telemetry.game_settings import passphrases
from services.sc_telemetry.setup import release_passphrase, set_up_in
from services.sc_gamelog.item_names import vehicle_name
from services.star_citizen.game_folder import ENVIRONMENTS

FRAME_STALE_S = 3.0
"""No frame for this long on an open stream: the player is in a menu or loading. The state is old then."""
RECENT_EVENTS = 200
GAME_GONE_S = 15.0
"""The game answered and is away for this long: it quit. Less is a stream that broke or a way through the menus."""
MONITOR_S = 1.0
GAME_LOG_CHECK_S = 5.0
FAILED_FRAMES_INCOMPATIBLE = 50
"""This many frames in a row that cannot be read at all: the game sends something the schema does not fit."""
MIN_STATE_INTERVAL_S = 0.2
LOG_EVERY_S = 30.0
DATA_DIR_NAME = "sc_telemetry"
ACTIONS_FILE = "actions.json"
"""The game actions the game listed last, for setting up commands while it is not running."""
ASK_FIRST = frozenset({"v_eject", "v_emergency_exit", "v_self_destruct"})
"""Game actions that always need the player's yes to a question, also when the player asked for them: one misheard
word would cost the ship or the pilot."""
VARIABLE_RECORD = "windows_variable.json"
"""Whether Core set the Windows variable. Core removes only a variable it set itself, never one set by hand."""

printr = Printr()


def _log(message: str, color: LogType = LogType.WARNING) -> None:
    printr.print(f"[SC Telemetry] {message}", color=color, server_only=True)


def _name(state: Any) -> str:
    return getattr(state, "value", str(state))


class _GameStart:
    """Tells a game that starts from one that runs already, by the states of the reader that waits for it."""

    def __init__(self, waiting: str, answers: tuple[str, ...]) -> None:
        self._waiting, self._answers = waiting, answers
        self._met = False
        self._away_since: Optional[float] = None
        self.started = False

    def state(self, state: str, detail: Optional[str]) -> None:
        if state == self._waiting and detail is None:
            if self._away_since is None:
                self._away_since = time.monotonic()
        elif state in self._answers:
            away, self._away_since = self._away_since, None
            if away is not None and (not self._met or time.monotonic() - away >= GAME_GONE_S):
                self.started = True
            self._met = True


class _StateSubscriber:
    """Gets the latest state at most once per interval, and None once when telemetry stops being live. Polls the
    frame counter on the event loop, so the reader thread never wakes a skill 20 times a second."""

    def __init__(self, service: "ScTelemetryService", callback: Callable, interval: float, loop, raw=False) -> None:
        self.service = service
        self.raw = raw
        self.callback = callback
        self.interval = max(MIN_STATE_INTERVAL_S, float(interval))
        self.failures = 0
        self.task = loop.create_task(self._run())

    async def _run(self) -> None:
        from services.action_origin import clear_authority

        clear_authority()
        name = getattr(self.callback, "__qualname__", repr(self.callback))
        seen = -1
        live = False
        while True:
            await asyncio.sleep(self.interval)
            frames = self.service.frames
            if frames == seen and self.service.live:
                continue
            seen = frames
            state = self.service.frame() if self.raw else self.service.state()
            if state is None and not live:
                continue
            live = state is not None
            try:
                result = self.callback(state)
                if inspect.isawaitable(result):
                    await asyncio.wait_for(result, CALLBACK_TIMEOUT_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # A skill's bug must not stop delivery.
                self.failures += 1
                if self.failures in (1, 10, 100):
                    _log(f"{name} failed on a state ({self.failures}x): {error!r}")


class ScTelemetryService:
    """Process-wide singleton (house pattern, like Printr/SkillCatalog)."""

    _instance: "ScTelemetryService | None" = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self) -> None:
        self.status_callback: Optional[Callable[[ScTelemetryStatus], Awaitable[None]]] = None
        """Set by WingmanCore to tell the client when the status changes."""
        self.passphrase_callback: Optional[Callable[[str], Awaitable[None]]] = None
        """Set by WingmanCore to keep a passphrase that was read from the game and that the game took."""
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._switching = asyncio.Lock()
        """Settings saved twice in a row must not start a second reader while the first is still stopping."""
        self._lock = threading.Lock()
        self._data = None
        self._updates = None
        self._reader = None
        self._connection = (None, "")
        self._enabled = False
        self._simulation = None
        # While the simulator plays, a second reader waits for the game: when it starts, the simulation ends.
        self._game_watch = None
        """The dev-mode simulator (simulator_control.SimulatorController) while it stands in for the game."""
        self.actions_allowed = False
        """Game actions only after the player allowed them in the settings (apply_settings)."""
        self._generation = 0
        """Raised on every start and stop. Callbacks of an older reader thread are dropped."""
        self._history = deque(maxlen=300)
        self._performance = PerformanceHistory()
        self._reset_handler()
        self._state: Optional[dict] = None
        self._last_frame_at = 0.0
        self._message = None
        self._contract = None
        self._session = 0
        self._sequence = None
        self._frames = 0
        self._failed_frames = 0
        self._reader_state = ""
        self._detail: Optional[str] = None
        self._unavailable: Optional[str] = None
        self._recent: deque[TelemetryEvent] = deque(maxlen=RECENT_EVENTS)
        self._subscribers: list[Subscriber] = []
        self._state_subscribers: list[_StateSubscriber] = []
        self._monitor_task: Optional[asyncio.Task] = None
        self._game_path = ""
        self._game_log = GameLogCheck()
        self._game_without_telemetry = False
        self._game_answers = False
        self._game_checked_at = 0.0
        self._published: Optional[ScTelemetryStatus] = None
        self._publishing: set[asyncio.Future] = set()
        self._logged_at: dict[str, float] = {}
        self._to_dict: Callable[[Any], dict] = lambda message: {}
        self._downed_off: Optional[Callable[[], None]] = None

    # --- lifecycle ----------------------------------------------------------

    @property
    def enabled(self) -> bool:
        """Switched on in the settings (the simulator aside)."""
        return self._enabled

    @property
    def running(self) -> bool:
        return self._reader is not None

    @property
    def actions_possible(self) -> bool:
        """Game actions can be sent at all: telemetry is on and the player allowed them. Without this a command
        that has no key to fall back on can only be refused, so it is not offered to the model."""
        return self.actions_allowed and self.running

    async def apply_settings(self, enabled: bool, game_path: str, *, port: int | None = None, passphrase: str = "", update_data: bool = False, actions: bool = False) -> None:
        """Reconnect only when the game endpoint or credentials change. `actions`: whether the player allowed game
        actions through the telemetry API (settings.sc_telemetry.actions, consent on record)."""
        self.actions_allowed = actions
        async with self._switching:
            self._game_path = game_path
            await asyncio.to_thread(self._clean_legacy_variable)
            connection = (port, passphrase if enabled else "")
            self._enabled = enabled
            # While the dev-mode simulator plays, it stays on whatever the settings say about the game.
            if self.running and connection != self._connection and self._simulation is None:
                await self._stop()
            self._connection = connection
            if (enabled or self._simulation is not None) and not self.running:
                await self._start()
                if self.running and update_data:
                    self._updates = asyncio.create_task(self._data.refresh())
            elif not enabled and self._simulation is None:
                await self._stop()
                self._unavailable = None
            await self._publish_status(force=True)

    async def simulate(self, simulation) -> None:
        """Read from the simulator instead of the game (simulation), or from the game again (None)."""
        async with self._switching:
            self._simulation = simulation
            await self._stop()
            if simulation is not None or self._enabled:
                await self._start()
            await self._publish_status(force=True)

    async def stop(self) -> None:
        async with self._switching:
            await self._stop()
            await self._publish_status(force=True)

    async def _start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._downed_off is None:
            # The only word that a player at health 0 is downed and not dead (situation.py); it costs nothing while
            # the log reader is off.
            from services.sc_gamelog.service import ScGameLogService

            self._downed_off = ScGameLogService().subscribe("incapacitated", self.incapacitated)
        try:
            from services.sc_telemetry import reader
            from services.sc_telemetry.schema import message_classes, to_dict

            from services.sc_telemetry.updates import DataSource

            message_classes()
            self._data = DataSource(Path(get_generated_files_dir(DATA_DIR_NAME)), self._log_limited)
        except Exception as error:  # gRPC or protobuf missing in the build, or a damaged schema file
            self._unavailable = f"{type(error).__name__}: {error}"
            _log(f"cannot read telemetry: {self._unavailable}", LogType.ERROR)
            return
        self._unavailable = None
        self._to_dict = to_dict
        self._generation += 1
        generation = self._generation
        with self._lock:
            self._reset_handler()
            self._sequence = None
            self._recent.clear()
            self._state = None
            self._last_frame_at = 0.0
            self._failed_frames = 0
            self._reader_state = ""
            self._detail = None
        port, passphrase = self._connection
        address = reader.ADDRESS if port is None else f"127.0.0.1:{port}"
        if self._simulation is not None:
            self._reader = self._simulation.reader(
                on_message=lambda message: self._on_message(generation, message),
                on_state=lambda state, detail: self._on_reader_state(generation, state, detail),
                on_error=lambda error: self._on_frame_error(generation, error),
            )
            self._reader.start()
            self._monitor_task = self._loop.create_task(self._monitor())
            _log("playing the simulator instead of the game", LogType.INFO)
            if self._enabled:
                self._watch_for_game(reader, address, passphrase, generation)
            return
        self._reader = reader.TelemetryReader(
            passphrase=passphrase,
            on_message=lambda message: self._on_message(generation, message),
            on_state=lambda state, detail: self._on_reader_state(generation, state, detail),
            on_error=lambda error: self._on_frame_error(generation, error),
            address=address,
            find_passphrases=lambda: passphrases(self._game_path),
            on_passphrase=lambda found: self._on_passphrase(generation, found),
        )
        self._reader.start()
        self._monitor_task = self._loop.create_task(self._monitor())
        _log(f"waiting for the game on {address}", LogType.INFO)

    def _watch_for_game(self, reader, address: str, passphrase: str, generation: int) -> None:
        """Waits for the game behind the simulator; when the game starts and sends its first frame, the simulator
        steps aside, so nobody plays with a forgotten simulator. Switched on while the game runs, it is what the
        player wants and stays until the game starts anew. The Wingmen get only the simulator's data meanwhile.
        Only with telemetry switched on."""
        loop = self._loop
        start = _GameStart(reader.WAITING, (reader.CONNECTED, reader.LIVE, reader.INCOMPATIBLE))

        def game_sent(_message) -> None:
            if start.started and generation == self._generation and self._game_watch is not None:
                asyncio.run_coroutine_threadsafe(self._game_returned(generation), loop)

        self._game_watch = reader.TelemetryReader(
            passphrase=passphrase,
            on_message=game_sent,
            on_state=start.state,
            on_error=lambda error: None,
            address=address,
            find_passphrases=lambda: passphrases(self._game_path),
            on_passphrase=lambda found: self._on_passphrase(generation, found),
        )
        self._game_watch.start()

    async def _game_returned(self, generation: int) -> None:
        if generation != self._generation or self._simulation is None:
            return
        from services.sc_telemetry.simulator_control import controller

        _log("the game started: the simulator steps aside", LogType.INFO)
        await controller.set_active(False)

    async def _stop(self) -> None:
        if self._game_watch is not None:
            watch, self._game_watch = self._game_watch, None
            await asyncio.to_thread(watch.stop)
        if self._reader is None:
            return
        if self._updates:
            self._updates.cancel()
            await asyncio.gather(self._updates, return_exceptions=True)
            self._updates = None
        reader, self._reader = self._reader, None
        self._generation += 1
        if self._monitor_task:
            self._monitor_task.cancel()
            self._monitor_task = None
        if not await asyncio.to_thread(reader.stop):
            _log("the reader thread did not stop in time; what it still reads is ignored")
        with self._lock:
            self._state = self._message = self._contract = None
            self._last_frame_at = 0.0
            self._history.clear()
            self._performance.clear()
            self._reader_state = ""
            self._detail = None
        self._game_without_telemetry = False

    # --- what skills read ---------------------------------------------------

    @property
    def frames(self) -> int:
        """Frames read since Core started; a cheap way to see whether anything new came."""
        return self._frames

    @property
    def last_frame_age(self) -> Optional[float]:
        """Seconds since the last frame; None before the first one."""
        with self._lock:
            return time.monotonic() - self._last_frame_at if self._last_frame_at else None

    @property
    def live(self) -> bool:
        """Frames are coming right now."""
        with self._lock:
            return self._state is not None and self._fresh()

    @property
    def answering(self) -> bool:
        """The game answers on the stream: live, or connected in a menu or loading. False while nothing answers,
        also when the game runs without telemetry, so a skill falls back to the game log."""
        return self._current_state() in (ScTelemetryState.CONNECTED, ScTelemetryState.LIVE)

    def _fresh(self) -> bool:
        return bool(self._last_frame_at) and time.monotonic() - self._last_frame_at < FRAME_STALE_S

    def state(self) -> Optional[dict]:
        """The current state of the ship and the pilot, or None when telemetry is not live (no game, menus,
        loading). A copy."""
        with self._lock:
            if self._state is None or not self._fresh():
                return None
            state = self._state
        # The handler builds a new state for every frame and never changes an old one, so it is copied outside
        # the lock.
        return copy.deepcopy(state)

    def frame(self) -> Optional[dict]:
        from services.sc_telemetry.schema import raw_frame

        with self._lock:
            message = self._message if self._fresh() else None
        return raw_frame(message) if message is not None else None

    def tracked_contract(self) -> Optional[dict]:
        with self._lock:
            return copy.deepcopy(self._contract) if self._fresh() else None

    @property
    def schema(self) -> dict:
        if self._data and self._data.schema:
            return dict(self._data.schema.info)
        return {"source": "bundled", "sdk_release": "sc-5.0.4", "game_build": None, "revision": 1}

    def _reset_handler(self):
        from services.sc_telemetry.situation import SituationTracker

        events = self._data.events if self._data else None
        self._handler = Handler(events)
        self._situation = SituationTracker()
        from services.sc_telemetry.cockpit import CockpitWatch

        self._cockpit = CockpitWatch()
        self._cockpit_recent: deque[dict] = deque(maxlen=RECENT_EVENTS)
        self._player: dict = {}
        self._history.clear()
        if events:
            for rule in events.rules:
                rule.reset()

    def situation(self):
        """Which mode fits what the player is doing (on_foot, ship, turret, ground_vehicle), its situation and
        whether the player is dead, downed or suffocating; empty while no frame has said
        (services/sc_telemetry/situation.py)."""
        from dataclasses import replace

        from services.sc_telemetry.situation import Situation

        with self._lock:
            if self._state is None:
                return Situation()
            return replace(self._situation.state)

    def cockpit(self) -> tuple[list[dict], list[dict]]:
        """(the cockpit's own log entries, oldest first; the alerts that hold now, empty while no frame comes)
        (services/sc_telemetry/cockpit.py CockpitWatch)."""
        with self._lock:
            alerts = copy.deepcopy(self._cockpit.alerts) if self._state is not None and self._fresh() else []
            return copy.deepcopy(list(self._cockpit_recent)), alerts

    def player_state(self) -> Optional[dict]:
        """The player's state as Core detects it, the same for the cockpit, the skills and the Wingmen's events:
        mode, situation, activity, life, suffocating and since when each holds (unix time). None while no frame
        comes."""
        with self._lock:
            if self._state is None or not self._fresh():
                return None
            return dict(self._player)

    def incapacitated(self, _event=None) -> None:
        """The Game.log's Incapacitated notice: health at 0 around now is being downed, not dead. The handler
        decides, and the situation follows it (_on_message)."""
        with self._lock:
            self._handler.mark_downed(time.time())

    def snapshot(self) -> Optional[dict]:
        """One frame and all its views, even if a newer one arrives during conversion."""
        from services.sc_telemetry.schema import raw_frame

        with self._lock:
            if self._message is None or not self._fresh():
                return None
            message = self._message
            result = {"session": (self._generation, self._session), "sequence": self._sequence,
                      "state": self._state, "contract": self._contract, "schema": self.schema,
                      "age_s": time.monotonic() - self._last_frame_at}
        return dict(copy.deepcopy(result), frame=raw_frame(message))

    def history(self, seconds: float = 60) -> list[dict]:
        cutoff = time.time() - min(300, max(0, seconds))
        with self._lock:
            return [dict(row) for row in self._history if row["time"] >= cutoff]

    def performance(self, seconds: float = 60) -> dict:
        """The game's debug statistics over the last `seconds`, at most ten minutes, one sample a second
        (performance.PerformanceHistory.trends): for trends on a screen and for a Wingman asked how the game runs.
        `state` says whether the game reports them at all."""
        with self._lock:
            return self._performance.trends(time.time(), seconds)

    def target(self) -> tuple:
        """Invalidate a proposal when the stream, vehicle or seat changes."""
        with self._lock:
            state = self._state if self._fresh() else None
            vehicle = (state or {}).get("vehicle") or {}
            player = (state or {}).get("player") or {}
            return self._generation, self._session, bool(state), vehicle.get("name"), player.get("seat")

    def actions(self) -> list[dict]:
        """The game actions of the connected game. Without one, the list the game gave last time: the player sets
        up commands with them before starting the game. Whether one runs is decided by the game when it is
        triggered (UNKNOWN_ACTION after a patch removed it)."""
        reader = self._reader
        live = [
            {"action_name": a.action_name, "category": a.category, "holdable": a.holdable,
             "asks_first": a.action_name in ASK_FIRST}
            for a in reader.actions
        ] if reader else []
        if live:
            return live
        try:
            known = json.loads((Path(get_generated_files_dir(DATA_DIR_NAME)) / ACTIONS_FILE).read_text(encoding="utf-8"))
            return [
                {"action_name": str(a["action_name"]), "category": str(a["category"]), "holdable": bool(a["holdable"]),
                 "asks_first": a["action_name"] in ASK_FIRST}
                for a in known
            ][:1000]
        except (OSError, ValueError, TypeError, KeyError):
            return []

    def _remember_actions(self) -> None:
        """Keep the game's action list for actions() while the game is not running. Runs on the reader thread."""
        reader = self._reader
        actions = [
            {"action_name": a.action_name, "category": a.category, "holdable": a.holdable}
            for a in (reader.actions if reader else ())
        ]
        if not actions:
            return
        path = Path(get_generated_files_dir(DATA_DIR_NAME)) / ACTIONS_FILE
        try:
            raw = json.dumps(actions, indent=0).encode("utf-8")
            if not path.exists() or path.read_bytes() != raw:
                from services.sc_gamelog.rules import _write_atomic

                _write_atomic(path, raw)
        except OSError as error:
            self._log_limited("actions", f"cannot keep the game's action list: {error!r}")

    async def trigger(self, name: str, hold_ms: int | None = None) -> str:
        from services.action_origin import player_confirmed, player_initiated

        if not self.actions_allowed:
            return "NOT_ALLOWED"
        if not player_initiated():
            return "PLAYER_REQUIRED"
        if name in ASK_FIRST and not player_confirmed():
            return "NOT_CONFIRMED"
        reader = self._reader
        if reader is None or not self.live:
            return "DISCONNECTED"
        return await asyncio.to_thread(reader.trigger, name, hold_ms)

    def recent(self, limit: int = 10, types: Optional[set[str]] = None) -> list[TelemetryEvent]:
        """The newest events first."""
        with self._lock:
            events = list(self._recent)
        events.reverse()
        if types:
            events = [event for event in events if event.type in types]
        return events[: max(0, limit)]

    def _event_loop(self) -> asyncio.AbstractEventLoop:
        """Core's loop once the reader started, so callbacks run where Core runs; the caller's before that."""
        if self._loop is not None and not self._loop.is_closed():
            return self._loop
        return asyncio.get_running_loop()

    def subscribe(self, event_type: str, callback: Callable) -> Callable[[], None]:
        """Call `callback(event)` for every event of this type ("*" for all). Returns the function that
        unsubscribes."""
        loop = self._event_loop()
        subscriber = Subscriber(event_type, callback, loop, _log)
        self._subscribers.append(subscriber)

        def off() -> None:
            if subscriber in self._subscribers:
                self._subscribers.remove(subscriber)
            subscriber.task.cancel()

        return off

    def subscribe_state(self, callback: Callable, interval: float = 1.0, *, raw=False) -> Callable[[], None]:
        """Call `callback(state)` with the latest state at most every `interval` seconds (0.2 at least), and with
        None once when telemetry stops being live. Returns the function that unsubscribes."""
        loop = self._event_loop()
        subscriber = _StateSubscriber(self, callback, interval, loop, raw)
        self._state_subscribers.append(subscriber)

        def off() -> None:
            if subscriber in self._state_subscribers:
                self._state_subscribers.remove(subscriber)
            subscriber.task.cancel()

        return off

    def status(self) -> ScTelemetryStatus:
        vehicle = None
        with self._lock:
            if self._state and self._fresh():
                if self._state.get("vehicle"):
                    vehicle = self._state["vehicle"]["display_name"]
                elif self._situation.state.mode == "ground_vehicle":
                    # A rover sends no vehicle; its seat says which one it is.
                    rover = ground_vehicle_of((self._state.get("player") or {}).get("seat"))
                    vehicle = vehicle_name(rover) if rover else None
        state = self._current_state()
        return ScTelemetryStatus(
            state=state,
            released=released(SC_TELEMETRY),
            # The simulator's vehicle too while it plays with the telemetry off.
            vehicle=vehicle if state in (ScTelemetryState.LIVE, ScTelemetryState.OFF) else None,
            detail=self._unavailable or self._detail or (
                f"{self.schema['sdk_release']} ({self.schema['source']})" if self.answering else None
            ),
            set_up_in=set_up_in(self._game_path) if self.running else [],
        )

    def _current_state(self) -> ScTelemetryState:
        if self._unavailable:
            return ScTelemetryState.UNAVAILABLE
        # Off in the settings is off, also while the simulator plays: the player has not switched it on.
        if not self.running or not self._enabled:
            return ScTelemetryState.OFF
        from services.sc_telemetry import reader

        if self._failed_frames >= FAILED_FRAMES_INCOMPATIBLE or self._reader_state == reader.INCOMPATIBLE:
            return ScTelemetryState.INCOMPATIBLE
        if self._reader_state in ("passphrase_missing", "passphrase_wrong", "passphrase_pending"):
            return ScTelemetryState(self._reader_state)
        if self._reader_state == reader.LIVE:
            return ScTelemetryState.LIVE if self._fresh() else ScTelemetryState.CONNECTED
        if self._reader_state == reader.CONNECTED:
            return ScTelemetryState.CONNECTED
        if self._game_without_telemetry:
            return ScTelemetryState.GAME_WITHOUT_TELEMETRY
        return ScTelemetryState.WAITING

    async def _publish_status(self, force: bool = False) -> None:
        status = self.status()
        if not force and status == self._published:
            return
        before = self._published
        if before is None or before.state != status.state or before.set_up_in != status.set_up_in:
            # Every step the reader takes, for support: waiting, connected, live, a wrong passphrase, the game
            # running without telemetry, and which game versions are set up.
            _log(
                f"state {_name(before.state) if before else 'none'} -> {_name(status.state)}"
                + (f", set up in {', '.join(status.set_up_in)}" if status.set_up_in else ", set up in no game version")
                + (f" ({status.detail})" if status.detail and status.state != ScTelemetryState.LIVE else ""),
                LogType.INFO,
            )
        self._published = status
        if self.status_callback:
            try:
                await self.status_callback(status)
            except Exception as error:
                _log(f"status broadcast failed: {error!r}")

    async def _monitor(self) -> None:
        """Turns what the thread and the clock say into the status the client sees: live goes back to connected
        when the frames stop (menus), and while nothing answers, the Game.log tells whether the game runs without
        telemetry."""
        while True:
            try:
                waiting = self._current_state() in (
                    ScTelemetryState.WAITING,
                    ScTelemetryState.GAME_WITHOUT_TELEMETRY,
                )
                now = time.monotonic()
                if not waiting or self._game_answers:
                    # The game answered on the port (a passphrase lockout, a game quitting): it runs with telemetry.
                    self._game_without_telemetry = False
                elif now - self._game_checked_at >= GAME_LOG_CHECK_S:
                    self._game_checked_at = now
                    self._game_without_telemetry = await asyncio.to_thread(
                        self._game_log.game_without_telemetry, self._game_path, ENVIRONMENTS
                    )
                await self._publish_status()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # The status is extra; the stream goes on without it.
                self._log_limited("monitor", f"status check failed: {error!r}")
            await asyncio.sleep(MONITOR_S)

    # --- the reader thread --------------------------------------------------

    def _on_passphrase(self, generation: int, passphrase: str) -> None:
        """The game took a passphrase from its own files: Wingman keeps it, without connecting again for it."""

        async def keep() -> None:
            if generation != self._generation:
                return
            self._connection = (self._connection[0], passphrase)
            _log("the game took the passphrase from its own settings: Wingman uses that one now", LogType.INFO)
            if self.passphrase_callback:
                try:
                    await self.passphrase_callback(passphrase)
                except Exception as error:
                    _log(f"cannot keep the passphrase: {type(error).__name__}")

        asyncio.run_coroutine_threadsafe(keep(), self._loop)

    def _on_message(self, generation: int, message: Any) -> None:
        if generation != self._generation:
            return
        t = time.time()
        frame = self._to_dict(message)
        with self._lock:
            if generation != self._generation:
                return
            if "header" in frame:
                sequence = int(frame["header"].get("sequence", 0))
                if sequence == self._sequence and self._message is not None:
                    # The same frame sent again: nothing new, but the stream is alive.
                    self._last_frame_at = time.monotonic()
                    self._performance.seen(t, "debug" in (frame.get("game") or {}))
                    return
                if self._sequence is not None and sequence < self._sequence:
                    # The game started again: its performance before that is another run's.
                    self._performance.clear()
                    self._reset_handler()
                    self._session += 1
                    self._recent.clear()
                    self._contract = None
                self._sequence = sequence
            # Every frame, also in menus and while loading: the details come once per revision (contract.rs).
            self._absorb_contract(frame)
            # The game's debug statistics, also in menus and while loading, where the frame rate still counts.
            reporting = "debug" in (frame.get("game") or {})
            self._performance.seen(t, reporting)
            if reporting and self._performance.due(t):
                from services.sc_telemetry.schema import raw_frame

                self._performance.sample(raw_frame(message), t)
            if "game" in frame and frame["game"].get("state") != "GAME_STATE_IN_GAME":
                if self._state is not None:
                    self._session += 1
                    self._reset_handler()
                self._state = self._message = None
                self._last_frame_at = 0.0
                return
            events = self._handler.update(frame, t)
            from services.sc_telemetry.situation import life_of

            # One verdict on death and being downed: the handler's, with its holds and respawn rules.
            situation = self._situation.update(frame, time.monotonic(), life=life_of(self._handler.latest))
            self._follow_player(situation, self._situation.activity(frame), t)
            previous = self._state or {}
            current = self._handler.latest
            for section, key in (("vehicle", "name"), ("player", "seat")):
                if (previous.get(section) or {}).get(key) != (current.get(section) or {}).get(key):
                    self._session += 1
                    break
            self._message = self._data.decode(message)
            if self._data.events and self._data.events.rules:
                from services.sc_telemetry.schema import raw_frame
                events += self._data.events.evaluate(self._handler.latest, raw_frame(self._message), t)
            state = self._handler.latest
            self._state = state
            self._cockpit_recent.extend(self._cockpit.update(state, t, self._handler))
            if not self._history or t - self._history[-1]["time"] >= 1:
                vehicle = state.get("vehicle") or {}
                instruments = vehicle.get("instruments", {})
                self._history.append({"time": t, "speed": instruments.get("speed"),
                    "hydrogen": instruments.get("hydrogen_fuel"), "quantum": instruments.get("quantum_fuel"),
                    "shields": (vehicle.get("shields") or {}).get("level"), "health": vehicle.get("health")})
            self._last_frame_at = time.monotonic()
            self._frames += 1
            self._failed_frames = 0
            self._recent.extend(events)
        broken = (state or {}).get("broken")
        if broken:
            self._log_limited("broken", f"part of a frame left out, a game patch may have changed it: {broken[0]}")
        if events:
            self._call_soon(self._deliver, generation, events)

    def _follow_player(self, situation, activity: Optional[str], t: float) -> None:
        """The player state for player_state(), with since when its mode and situation and its activity hold."""
        previous = self._player
        layout = (situation.mode, situation.situation)
        since = previous["since"] if (previous.get("mode"), previous.get("situation")) == layout else t
        activity_since = previous["activity_since"] if previous.get("activity") == activity else t
        self._player = {"mode": situation.mode, "situation": situation.situation, "activity": activity,
                        "life": situation.life, "suffocating": situation.suffocating, "since": since,
                        "activity_since": activity_since}

    def _absorb_contract(self, frame: dict) -> None:
        """The tracked contract, kept between frames like the SDK's ContractLatch (contract.rs): its details arrive
        once per revision. A frame without a tracked contract, or with revision 0, clears it. A new revision without
        details keeps the old ones, marked pending, until its own arrive. Runs under the lock."""
        contract = ((frame.get("actor") or {}).get("state") or {}).get("tracked_contract") or {}
        revision = int(contract.get("revision") or 0)
        if not revision:
            self._contract = None
            return
        details = contract.get("details")
        if details is not None:
            details = copy.deepcopy(details)
            if "ends_at_unix_ms" in details:
                details["ends_at_unix_ms"] = int(details["ends_at_unix_ms"])
            self._contract = {"revision": revision, "details": details, "details_revision": revision, "pending": False}
        elif self._contract is None:
            self._contract = {"revision": revision, "details": None, "details_revision": 0, "pending": True}
        else:
            self._contract["revision"] = revision
            self._contract["pending"] = self._contract["details_revision"] != revision

    def _on_frame_error(self, generation: int, error: Exception) -> None:
        if generation != self._generation:
            return
        with self._lock:
            self._failed_frames += 1
            failed = self._failed_frames
            if failed == FAILED_FRAMES_INCOMPATIBLE:
                self._detail = f"frames cannot be read: {type(error).__name__}: {error}"
        self._log_limited("frame", f"frame skipped ({failed} in a row): {type(error).__name__}: {error}")

    def _on_reader_state(self, generation: int, state: str, detail: Optional[str]) -> None:
        if generation != self._generation:
            return
        from services.sc_telemetry import reader

        with self._lock:
            if state == reader.CONNECTED:
                self._data.activate()
                self._reset_handler()
            if self._reader_state == reader.INCOMPATIBLE and state == reader.CONNECTED:
                # Every retry opens the call before the game refuses it. The same game stays incompatible until
                # a frame comes or it closes.
                return
            if state not in (reader.CONNECTED, reader.LIVE):
                self._session += 1
                self._state = self._message = self._contract = None
                self._last_frame_at = 0.0
                self._reset_handler()
            self._reader_state = state
            self._game_answers = state == reader.WAITING and detail == reader.ANSWERED
            if state == reader.INCOMPATIBLE:
                self._detail = detail
            elif self._failed_frames < FAILED_FRAMES_INCOMPATIBLE:
                self._detail = None
        if state == reader.CONNECTED:
            self._remember_actions()
            if self._simulation is None:
                release_passphrase(self._game_path)
        if state == reader.INCOMPATIBLE:
            self._log_limited("incompatible", f"the game answers in a way Wingman does not know: {detail}")
        elif state in (reader.CONNECTED, reader.LIVE):
            _log(f"telemetry {state}", LogType.INFO)
        self._call_soon(self._schedule_publish)

    def _call_soon(self, function: Callable, *args: Any) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(function, *args)
        except RuntimeError:  # The loop closed while Core shuts down.
            pass

    def _schedule_publish(self) -> None:
        """Runs on the event loop. The task is kept until it is done, or the loop may drop it half way."""
        task = asyncio.ensure_future(self._publish_status())
        self._publishing.add(task)
        task.add_done_callback(self._publishing.discard)

    def _deliver(self, generation: int, events: list[TelemetryEvent]) -> None:
        """Runs on the event loop."""
        if generation != self._generation:
            return
        for event in events:
            for subscriber in list(self._subscribers):
                if subscriber.wants(event):
                    subscriber.offer(event)

    def _log_limited(self, kind: str, message: str) -> None:
        """At most one line per kind every LOG_EVERY_S: a fault can repeat 20 times a second."""
        now = time.monotonic()
        if now - self._logged_at.get(kind, -LOG_EVERY_S) >= LOG_EVERY_S:
            self._logged_at[kind] = now
            _log(message)

    # --- the switch in the game (Windows) -------------------------------------

    def _clean_legacy_variable(self) -> None:
        """Remove only the pre-5.0 switch recorded as ours."""
        if not windows_env.MANAGED:
            return
        record = Path(get_generated_files_dir(DATA_DIR_NAME)) / VARIABLE_RECORD
        try:
            if json.loads(record.read_text(encoding="utf-8")).get("set_by_core") is True:
                if windows_env.is_set():
                    windows_env.set_variable(False)
                record.unlink(missing_ok=True)
        except FileNotFoundError:
            return
        except (OSError, ValueError, AttributeError) as error:
            _log(f"cannot clean up the old telemetry switch: {error!r}", LogType.ERROR)
