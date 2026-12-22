"""The telemetry simulator: plays the scenarios of simulator.py into Core as if the game sent them.

A SimulatedReader stands in for the gRPC TelemetryReader, so the service, its events, the live view and the
wingmen see the simulated frames exactly like the game's. The player (Simulator) keeps a scenario's timeline:
playing, paused, looping, at any speed; a jump to a beat loads that beat's state at once, and one beat can repeat
over and over, so a situation stays on screen while a cockpit is built for it. The cockpit switches between the
simulator and the game; it needs neither dev mode nor telemetry switched on. The beats' Game.log records go
through the game log's own rules and state (SimulatedGameLog), never into the real reader or its history. While
the simulator is active, the skills read that log and get its events in place of the game's
(ScGameLogService.simulate), as they get its telemetry.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from types import SimpleNamespace
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional

from services.sc_telemetry.situation import SituationTracker
from services.sc_telemetry.simulator import (
    CATALOG,
    PLAYER,
    POWER_ORDER,
    SCENARIOS,
    Timeline,
    _clamped,
    render,
    timeline,
)

POWER_ACTIONS = {
    "v_power_toggle_shields": frozenset({"shield_generators", "shield_emitters"}),
    "v_power_toggle_thrusters": frozenset({"engines"}),
    "v_power_toggle_weapons": frozenset({"weapons"}),
}
SET_POWER = {
    f"v_power_set_{name}_{'on' if on else 'off'}": (systems, on)
    for name, systems in (("thrusters", frozenset({"engines"})), ("weapons", frozenset({"weapons"})),
                          ("shields", frozenset({"shield_generators", "shield_emitters"})))
    for on in (True, False)
}
"""The sequences and the commands that name a state set it rather than toggle it: these switch one group on or off,
whatever it was."""
SET_ACTIONS = ("v_deploy_landing_system", "v_retract_landing_system", "v_vtol_on", "v_vtol_off",
               "v_power_set_on", "v_power_set_off", "v_lights_on", "v_lights_off", *SET_POWER)
ACTIONS = ("v_toggle_landing_system", "v_vtol_toggle", "v_lights", "v_ifcs_vector_decoupling_toggle",
           "v_power_toggle", *POWER_ACTIONS, *SET_ACTIONS)
"""The game actions the default Wingmen send (templates/configs/Star Citizen), which the simulator carries out."""
LISTED = json.loads(Path(__file__).with_name("simulator_actions.json").read_bytes())
"""Every action Star Citizen lists as triggerable, with the game's category and whether it can be held (LIVE 5.0,
2026-12-20), so the command editor offers on the simulator what it offers on the game. The three that are always
asked about (service.ASK_FIRST) were added by hand, their category is a guess. One the simulator does not carry out is accepted and changes nothing, as the game
does with some of its own."""
_LISTED_NAMES = frozenset(action["action_name"] for action in LISTED)
_HOLDABLE = frozenset(action["action_name"] for action in LISTED if action["holdable"])
GEAR_SECONDS = 3.3
"""How long the gear takes to move, measured in a real round."""

DELAY = 8.0
"""Seconds per beat for the scenarios that follow --delay (demo and the quantum jumps keep their own length)."""
SPEEDS = (0.25, 0.5, 1.0, 2.0, 4.0)
SENT_PER_SECOND = 10
"""Frames the simulator sends a second, half the game's 20 (simulator.FRAMES_PER_SECOND): the cockpit asks twice a
second and skills at most five times, and each frame costs a protobuf round trip, a few per cent of a laptop's CPU."""
UNCHANGED_EVERY_S = 1.0
"""A frame that has not changed (paused, a held state) goes again only this often, as the game repeats one: the
stream stays live (service.FRAME_STALE_S) and nothing is decoded for nothing."""


LOG_EVENTS = 200
"""Game.log events the simulated log keeps, as many as the real reader (sc_gamelog.service.RECENT_EVENTS)."""


@lru_cache(maxsize=1)
def _rules():
    from services.sc_gamelog.reader import Instructions, bundled_bytes

    return Instructions.load(bundled_bytes())


class SimulatedGameLog:
    """The Game.log a scenario writes, read by the same rules and state as the game's (services/sc_gamelog): the
    cockpit gets the log's view of the simulated moment as it would of the game's."""

    ENVIRONMENT = "SIMULATOR"

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        from services.sc_gamelog.reader import Reader
        from services.sc_gamelog.state import State

        rules = _rules()
        self._reader = Reader(rules)
        self._state = State(rules.data["lookups"])
        self._recent: deque = deque(maxlen=LOG_EVENTS)
        self._count = 0
        self.write(f"User Login Success Handle[{PLAYER}]", time.time(), quiet=True)

    def write(self, record: str, at: float, quiet: bool = False) -> list:
        """One record written at unix time `at`; the events it makes (none when `quiet`: a login is no news)."""
        from datetime import UTC, datetime

        from services.sc_gamelog.service import game_events

        stamp = datetime.fromtimestamp(at, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        event = self._reader.parse(f"<{stamp}> {record}")
        if event is None or event.errors or event.event_type == "diagnostic":
            return []
        self._count += 1
        rows = self._state.apply(event, f"simulator-{self._count}", "simulator")
        events = [] if quiet else game_events(rows, event, self.ENVIRONMENT, False)
        self._recent.extend(events)
        return events

    def state(self) -> dict:
        public = self._state.public()
        public["environment"] = self.ENVIRONMENT
        return public

    def recent(self, limit: int = LOG_EVENTS) -> list:
        """Newest first, like ScGameLogService.recent."""
        return list(reversed(self._recent))[:limit]


class Simulator:
    """A scenario's timeline with a play head. Thread-safe: the reader thread renders while the API changes it."""

    def __init__(self, scenario: str = "demo", *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self.loop = True
        self.playing = True
        self.speed = 1.0
        self.live_only = False
        # Values set by the game actions the Wingmen take (act), on top of the timeline.
        self.overrides: dict[str, Any] = {}
        self.repeat: Optional[int] = None
        """The beat that plays over and over, or None to play on."""
        self._settle: Optional[tuple[float, str, Any]] = None
        self.log = SimulatedGameLog()
        """The Game.log the scenario writes: each beat's records as the play head enters it."""
        self.on_log: Optional[Callable[[list], None]] = None
        """Called with the events of the records just written (the controller tells the handler of a downed pilot)."""
        self._logged: Optional[int] = None
        self._load(scenario)

    def _load(self, scenario: str) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario: {scenario}")
        self.scenario = scenario
        self._line: Timeline = timeline(scenario, DELAY)
        self._t = 0.0
        self._held: Optional[int] = None
        self._last = self._clock()
        self.repeat = None
        self.overrides.clear()
        self._settle = None
        self._logged = None

    def _write_log(self, index: int) -> None:
        """The records of the beats the play head entered since the last call. Going back (a loop, a jump, a beat
        played again from an earlier one) starts the log over and writes every beat up to this one, dated when the
        play head passed it, so the log tells the story the beat is in."""
        if index == self._logged:
            return
        if self._logged is None or index < self._logged:
            self.log.reset()
            first = 0
        else:
            first = self._logged + 1
        self._logged = index
        now = time.time()
        written = []
        for i in range(first, index + 1):
            start, _, item, _, _ = self._line.spans[i]
            at = now - max(0.0, self._t - start) / (self.speed or 1.0)
            for record in item.records:
                written += self.log.write(record, at)
        if written and self.on_log:
            self.on_log(written)

    # --- the play head ---

    def _advance(self) -> None:
        now = self._clock()
        if self.playing:
            self._t += (now - self._last) * self.speed
            duration = self._line.duration
            if self.repeat is not None:
                start, length = self._line.spans[self.repeat][:2]
                if self._t >= start + length:
                    # Back to the beat's start: its change plays again, from the state before it.
                    self._t = start + ((self._t - start) % length if length else 0.0)
                    self._held = None
            elif self._t >= duration:
                if self.loop:
                    self._t %= duration
                    self._held = None
                else:
                    self._t = duration - 1e-6
                    self.playing = False
        self._last = now

    def _beat_index(self) -> int:
        starts = self._line.starts
        index = 0
        for i, start in enumerate(starts):
            if start <= self._t:
                index = i
        return index

    def state(self) -> dict:
        """The game's state now: the timeline, a jumped-to beat held at its target, the overrides on top."""
        with self._lock:
            self._advance()
            if self._settle and self._clock() >= self._settle[0]:
                _, key, value = self._settle
                self.overrides[key] = value
                self._settle = None
            index = self._beat_index()
            self._write_log(index)
            if self._held is not None and self._held != index:
                self._held = None
            if self._held is not None:
                start, duration, item, before, after = self._line.spans[index]
                state = {**after, "vsi": 0.0, "beat": item}
            else:
                state = self._line.at(self._t)
            return {**state, **self.overrides}

    def frame(self) -> dict:
        state = self.state()
        return render(state, self._t, self.live_only)

    # --- game actions, as the game takes them (TriggerGameAction) ---

    def act(self, name: str) -> str:
        """Carries out one of the actions the default Wingmen send, on the simulated ship, as an override like
        a value pinned in the editor: the gear moves through DEPLOYING or RETRACTING in the time the game takes.
        Returns the game's status name."""
        with self._lock:
            state = self.state()
            if not state.get("linked", True) or not state.get("ship"):
                return "FILTERED"  # No ship to act on, as the game refuses one in a menu.
            if name in ("v_toggle_landing_system", "v_deploy_landing_system", "v_retract_landing_system"):
                down = state["gear"] in ("DEPLOYED", "DEPLOYING")
                lower = not down if name == "v_toggle_landing_system" else name == "v_deploy_landing_system"
                if lower != down:
                    self.overrides["gear"] = "DEPLOYING" if lower else "RETRACTING"
                    self._settle = (self._clock() + GEAR_SECONDS, "gear", "DEPLOYED" if lower else "RETRACTED")
            elif name in ("v_vtol_toggle", "v_vtol_on", "v_vtol_off"):
                return "OK"  # VTOL follows the gear here (the recordings show it moving with it).
            elif name == "v_lights":
                self.overrides["lights"] = not (state.get("lights") if state.get("lights") is not None else True)
            elif name in ("v_lights_on", "v_lights_off"):
                self.overrides["lights"] = name == "v_lights_on"
            elif name == "v_ifcs_vector_decoupling_toggle":
                self.overrides["coupled"] = not state.get("coupled", True)
            elif name == "v_power_toggle":
                self.overrides["power"] = not state.get("power")
            elif name in ("v_power_set_on", "v_power_set_off"):
                self.overrides["power"] = name == "v_power_set_on"
            elif name in SET_POWER:
                systems, on = SET_POWER[name]
                powered = set(POWER_ORDER if state.get("powered") is None else state["powered"])
                powered = powered | systems if on else powered - systems
                self.overrides["powered"] = None if powered >= set(POWER_ORDER) else frozenset(powered)
            elif name in POWER_ACTIONS:
                powered = set(POWER_ORDER if state.get("powered") is None else state["powered"])
                systems = POWER_ACTIONS[name]
                powered = powered - systems if systems <= powered else powered | systems
                self.overrides["powered"] = None if powered >= set(POWER_ORDER) else frozenset(powered)
            elif name not in _LISTED_NAMES:
                return "UNKNOWN_ACTION"
            return "OK"

    # --- what the controller changes ---

    def jump(self, index: int) -> None:
        """Loads a beat's state at once and plays on from there."""
        with self._lock:
            if not 0 <= index < len(self._line.spans):
                raise ValueError(f"no beat {index} in {self.scenario}")
            self._t = self._line.spans[index][0]
            self._held = index
            self._last = self._clock()
            if self.repeat is not None and self.repeat != index:
                self.repeat = None

    def repeat_beat(self, index: Optional[int]) -> None:
        """Plays one beat over and over from its start (None: plays on into the next when it ends)."""
        with self._lock:
            if index is None:
                self.repeat = None
                return
            if not 0 <= index < len(self._line.spans):
                raise ValueError(f"no beat {index} in {self.scenario}")
            if self._beat_index() != index or self._held is not None:
                self._t = self._line.spans[index][0]
                self._held = None
                self._last = self._clock()
            self.repeat = index

    def seek(self, seconds: float) -> None:
        with self._lock:
            self._t = min(max(0.0, seconds), self._line.duration - 1e-6)
            self._held = None
            self._last = self._clock()
            if self.repeat is not None and self._beat_index() != self.repeat:
                self.repeat = None

    def update(self, *, scenario: Optional[str] = None, playing: Optional[bool] = None, loop: Optional[bool] = None,
               speed: Optional[float] = None, beat: Optional[int] = None, seek: Optional[float] = None,
               repeat: Optional[int] = None) -> None:
        """None leaves a part as it is; repeat=-1 stops repeating a beat."""
        with self._lock:
            self._advance()
            if scenario is not None and scenario != self.scenario:
                self._load(scenario)
            if playing is not None:
                self.playing = playing
                self._last = self._clock()
            if loop is not None:
                self.loop = loop
            if speed is not None:
                if speed not in SPEEDS:
                    raise ValueError(f"speed is one of {SPEEDS}")
                self.speed = speed
            if seek is not None:
                self.seek(seek)
            if beat is not None:
                self.jump(beat)
            if repeat is not None:
                self.repeat_beat(None if repeat < 0 else repeat)

    # --- what the controller shows ---

    def status(self) -> dict:
        self.state()
        with self._lock:
            index = self._beat_index()
            start, duration, item, _, _ = self._line.spans[index]
            progress = 1.0 if self._held == index else (self._t - start) / duration if duration else 1.0
            return {
                "scenario": self.scenario,
                "playing": self.playing,
                "loop": self.loop,
                "speed": self.speed,
                "time": self._t,
                "duration": self._line.duration,
                "beat": index,
                "progress": min(max(progress, 0.0), 1.0),
                "repeat": self.repeat,
            }


DETECT_FPS = 10
"""Frames a second when the catalog runs the detection over a scenario: enough for the 1.5 s a mode takes to settle."""


def beat_states(line: Timeline) -> list[tuple[Optional[str], Optional[str]]]:
    """The mode and situation the live detection (situation.py) shows for the most of each beat, played from the
    scenario's start as the controller plays it."""
    tracker = SituationTracker()
    seen: list[dict[tuple, int]] = [{} for _ in line.spans]
    index = 0
    for tick in range(int(line.duration * DETECT_FPS)):
        t = tick / DETECT_FPS
        while index + 1 < len(line.starts) and line.starts[index + 1] <= t:
            index += 1
        state = tracker.update(_clamped(render(line.at(t), t)), t)
        key = (state.mode, state.situation)
        seen[index][key] = seen[index].get(key, 0) + 1
    return [max(counts, key=counts.get) if counts else (None, None) for counts in seen]


@lru_cache(maxsize=1)
def scenarios() -> list[dict]:
    """The catalog of situations in its order, with the beats of those that are built and the mode and situation
    each beat brings on screen: what the controller offers (every built scenario) and what is still to build."""
    result = []
    for entry in CATALOG:
        built = entry["id"] in SCENARIOS
        line = timeline(entry["id"], DELAY) if built else None
        states = beat_states(line) if line else []
        result.append({
            "id": entry["id"],
            "mode": entry["mode"],
            "situations": [situation or "" for situation in entry["situations"]],
            "recordings": list(entry["recordings"]),
            "video": entry["video"],
            "playable": built,
            "duration": line.duration if line else 0.0,
            "beats": [{"index": i, "label": item.label, "start": start, "duration": duration, "mode": mode,
                       "situation": situation}
                      for i, ((start, duration, item, _, _), (mode, situation)) in enumerate(zip(line.spans, states))]
            if line else [],
        })
    return result


def target(mode: str, situation: Optional[str] = None) -> tuple[str, int]:
    """(scenario, beat) that shows this mode and situation best: the preview's moment of it (preview.MOMENTS).
    ValueError for a state the cockpit does not have."""
    from services.sc_telemetry.preview import MOMENTS

    try:
        scenario, beat, _ = MOMENTS[(mode, situation or None)]
    except KeyError:
        raise ValueError(f"no simulator scenario for {mode} / {situation}") from None
    return scenario, beat


class SimulatedReader:
    """Stands in for reader.TelemetryReader: sends the simulator's frames to the service (SENT_PER_SECOND), as
    protobuf messages built the way the game's arrive, and takes the default Wingmen's game actions. A frame
    equal to the last is sent again only now and then, under its old sequence number, as the game repeats one."""

    actions = tuple(SimpleNamespace(**action) for action in LISTED)

    def __init__(self, simulator: Simulator, on_message: Callable[[object], None],
                 on_state: Callable[[str, Optional[str]], None], on_error: Callable[[Exception], None]) -> None:
        self._simulator = simulator
        self._on_message, self._on_state, self._on_error = on_message, on_state, on_error
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sc-telemetry-simulator", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        self._stop.set()
        if self._thread is None:
            return True
        self._thread.join(2.0)
        return not self._thread.is_alive()

    def trigger(self, name: str, hold_ms: Optional[int] = None) -> str:
        from services.action_origin import player_initiated

        if not player_initiated():
            return "PLAYER_REQUIRED"
        if hold_ms and name not in _HOLDABLE:
            return "HOLD_NOT_ALLOWED"
        return self._simulator.act(name)

    def _run(self) -> None:
        from google.protobuf.json_format import ParseDict

        from services.sc_telemetry import reader
        from services.sc_telemetry.schema import message_classes

        response_cls = message_classes()[1]
        self._on_state(reader.CONNECTED, None)
        live = False
        sequence = 0
        last: Optional[dict] = None
        message = None
        sent_at = 0.0
        while not self._stop.is_set():
            try:
                frame = _clamped(self._simulator.frame())
                now = time.monotonic()
                changed = message is None or frame != last
                if changed:
                    message = ParseDict(frame, response_cls())
                    sequence += 1
                    message.header.sequence = sequence
                    message.game.state = 3  # GAME_STATE_IN_GAME
                    last = frame
                if changed or now - sent_at >= UNCHANGED_EVERY_S:
                    if not live:
                        self._on_state(reader.LIVE, None)
                        live = True
                    sent_at = now
                    self._on_message(message)
            except Exception as error:  # noqa: BLE001 - one bad frame, the simulation goes on
                self._on_error(error)
            self._stop.wait(1 / SENT_PER_SECOND)
        self._on_state(reader.STOPPED, None)


class SimulatorController:
    """The one simulator of this Core process and whether it feeds the telemetry service."""

    def __init__(self) -> None:
        from services.sc_telemetry.cockpit import CockpitWatch
        from services.sc_telemetry.handler import Handler

        self.simulator = Simulator()
        self.simulator.on_log = self._logged
        self.active = False
        self._tracker = SituationTracker()
        self._previews = 0
        # The preview's own handler and watch: the cockpit's log and alerts while the simulator feeds nothing.
        self._handler = Handler()
        self._watch = CockpitWatch()
        self._entries: deque[dict] = deque(maxlen=LOG_EVENTS)
        self._scenario = self.simulator.scenario

    def _logged(self, events: list) -> None:
        """The simulated Game.log's new events. While the simulator stands in for the game they go to the skills
        like the game log's, and with them the Incapacitated notice to the telemetry service, which subscribes to
        it (ScTelemetryService.incapacitated). The preview's own handler hears of it either way."""
        if any(event.type == "incapacitated" for event in events):
            self._handler.mark_downed(time.time())
        if self.active:
            from services.sc_gamelog.service import ScGameLogService

            ScGameLogService().deliver_simulated(events)

    def gamelog(self) -> tuple[Optional[dict], list]:
        """The simulated Game.log's state and its recent events, newest first, as ScGameLogService gives them."""
        with self.simulator._lock:
            return self.simulator.log.state(), self.simulator.log.recent()

    def cockpit(self) -> tuple[list[dict], list[dict]]:
        """(the preview's telemetry and cockpit entries, oldest first; its alerts now)."""
        return list(self._entries), list(self._watch.alerts)

    def reader(self, on_message, on_state, on_error) -> SimulatedReader:
        return SimulatedReader(self.simulator, on_message, on_state, on_error)

    async def set_active(self, active: bool) -> None:
        from services.sc_telemetry.service import ScTelemetryService

        from services.sc_gamelog.service import ScGameLogService

        if active == self.active:
            return
        self.active = active
        # The game's log and its telemetry step aside together, and come back together.
        ScGameLogService().simulate(self if active else None)
        await ScTelemetryService().simulate(self if active else None)

    def preview(self) -> dict:
        """The simulator's frame now, with the mode and situation it brings, for the cockpit while the game sends
        nothing. Unlike set_active it feeds neither the telemetry service nor the Wingmen: they never take a
        simulated situation for the game's."""
        from services.sc_telemetry.cockpit import CockpitWatch, from_telemetry
        from services.sc_telemetry.handler import Handler

        frame = _clamped(self.simulator.frame())
        self._previews += 1
        if self.simulator.scenario != self._scenario:
            # Another story: what the last one raised is no part of it.
            self._scenario = self.simulator.scenario
            self._handler, self._watch = Handler(), CockpitWatch()
            self._entries.clear()
        now = time.time()
        events = self._handler.update(frame, now)
        self._entries.extend(from_telemetry(event) for event in events)
        self._entries.extend(self._watch.update(self._handler.latest, now, self._handler))
        situation = self._tracker.update(frame, time.monotonic())
        return {"frame": frame, "mode": situation.mode, "situation": situation.situation, "frames": self._previews}

    def show(self, mode: str, situation: Optional[str] = None) -> None:
        """Plays the beat that shows this mode and situation (target) over and over, so a cockpit for it gets live
        values at once. ValueError for an unknown state."""
        scenario, beat = target(mode, situation)
        self.simulator.update(scenario=scenario, playing=True, repeat=beat)

    def status(self) -> dict:
        return {"active": self.active, **self.simulator.status(), "speeds": list(SPEEDS),
                "scenarios": scenarios()}


controller = SimulatorController()
