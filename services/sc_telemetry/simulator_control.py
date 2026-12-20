"""The dev-mode simulator: plays the scenarios of simulator.py into Core as if the game sent them.

A SimulatedReader stands in for the gRPC TelemetryReader, so the service, its events, the live view and the
wingmen see the simulated frames exactly like the game's. The player (Simulator) keeps a scenario's timeline:
playing, paused, looping, at any speed; a jump to a beat loads that beat's state at once, and overrides pin state
values on top of the timeline, so a developer can set up a test situation by hand. Only in dev mode
(settings.debug_mode); WingmanCore checks that before every call.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
import time
from functools import lru_cache
from typing import Any, Callable, Optional

from services.sc_telemetry.simulator import (
    CATALOG,
    FRAMES_PER_SECOND,
    PLACES,
    POWER_ORDER,
    SCENARIOS,
    SHIPS,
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
ACTIONS = ("v_toggle_landing_system", "v_vtol_toggle", "v_lights", "v_ifcs_vector_decoupling_toggle",
           "v_power_toggle", *POWER_ACTIONS)
"""The game actions the default Wingmen send (templates/configs/Star Citizen), which the simulator carries out."""
GEAR_SECONDS = 3.3
"""How long the gear takes to move, measured in a real round."""

DELAY = 8.0
"""Seconds per beat for the scenarios that follow --delay (demo and the quantum jumps keep their own length)."""
SPEEDS = (0.25, 0.5, 1.0, 2.0, 4.0)

LAMPS = ["NOMINAL", "MINOR_ON", "MINOR_FLASHING", "MAJOR_ON", "MAJOR_FLASHING"]


def _number(group: str, key: str, low: float, high: float, step: float, unit: str = "") -> dict:
    return {"group": group, "key": key, "kind": "number", "min": low, "max": high, "step": step, "unit": unit,
            "choices": []}


def _toggle(group: str, key: str) -> dict:
    return {"group": group, "key": key, "kind": "toggle", "min": None, "max": None, "step": None, "unit": "",
            "choices": []}


def _choice(group: str, key: str, choices: list[str]) -> dict:
    return {"group": group, "key": key, "kind": "choice", "min": None, "max": None, "step": None, "unit": "",
            "choices": choices}


CONTROLS: list[dict] = [
    _choice("player", "locomotion", ["on_foot", "eva", "seated"]),
    _choice("player", "place", list(PLACES)),
    _toggle("player", "contract"),
    _choice("ship", "ship", list(SHIPS)),
    # Off: seated, but the game does not describe the ship yet (some 7 s after sitting down and before standing up).
    _toggle("ship", "linked"),
    _toggle("ship", "power"),
    _toggle("ship", "landed"),
    _choice("ship", "gear", ["DEPLOYED", "RETRACTING", "RETRACTED", "DEPLOYING"]),
    _choice("ship", "master", ["NAVIGATION", "SCM"]),
    _choice("ship", "operator", ["INACTIVE", "FLIGHT", "COMBAT", "TURRET", "MISSILE", "SCANNING", "MINING",
                                  "QUANTUM_NAVIGATION", "REFUEL", "SALVAGE"]),
    _toggle("flight", "planet"),
    _number("flight", "speed", 0, 1300, 1, "m/s"),
    _number("flight", "altitude", 0, 60000, 10, "m"),
    _number("flight", "ground", 0, 5000, 10, "m"),
    _number("flight", "heading", 0, 359, 1, "°"),
    _number("flight", "g", 0, 12, 0.1, "G"),
    _toggle("flight", "boosting"),
    _number("defense", "front", 0, 1, 0.01),
    _number("defense", "back", 0, 1, 0.01),
    _number("defense", "left", 0, 1, 0.01),
    _number("defense", "right", 0, 1, 0.01),
    _number("defense", "hull", 0, 1, 0.01),
    _choice("defense", "hit", LAMPS),
    _choice("defense", "misl", LAMPS),
    _choice("defense", "prox", LAMPS),
    _choice("defense", "radr", LAMPS),
    _choice("defense", "thr", LAMPS),
    _choice("defense", "cool", LAMPS),
    _toggle("defense", "firing"),
    _number("defense", "decoys", 0, 60, 1),
    _number("defense", "noise", 0, 20, 1),
    _choice("quantum", "qt", ["OFF", "IDLE", "ALIGNING", "TRAVELING", "COOLDOWN"]),
    _number("quantum", "spool", 0, 1, 0.01),
    _number("quantum", "calib", 0, 1, 0.01),
    _number("quantum", "distance", 0, 2.0e10, 1.0e8, "m"),
    _number("fuel", "hydrogen", 0, 1, 0.01),
    _number("fuel", "quantum_fuel", 0, 1, 0.01),
    _number("fuel", "boost", 0, 1, 0.01),
    _number("vitals", "health", 0, 100, 1),
    _number("vitals", "oxygen", 0, 1, 0.01),
    _number("vitals", "heart", 40, 190, 1, "BPM"),
    _number("vitals", "body", 33, 41, 0.1, "°C"),
    _number("vitals", "hunger", 0, 100, 1),
    _number("vitals", "thirst", 0, 100, 1),
    _number("environment", "temp", -120, 80, 0.5, "°C"),
    _toggle("environment", "breathable"),
    _number("environment", "pressure", 0, 2, 0.01, "atm"),
    _number("environment", "gravity", 0, 3, 0.01, "G"),
    _number("environment", "radiation", 0, 3, 0.01),
]
"""What the editor offers, grouped by use case. Every key is a key of the simulator's state (simulator.START)."""

_KINDS = {control["key"]: control for control in CONTROLS}


def _coerce(key: str, value: Any) -> Any:
    """A value from the editor as the state keeps it; ValueError when it does not fit the control."""
    control = _KINDS.get(key)
    if control is None:
        raise ValueError(f"unknown state key: {key}")
    if control["kind"] == "toggle":
        if not isinstance(value, bool):
            raise ValueError(f"{key} takes true or false")
        return value
    if control["kind"] == "choice":
        if value not in control["choices"]:
            raise ValueError(f"{key} takes one of {control['choices']}")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} takes a number")
    return min(max(float(value), control["min"]), control["max"])


class Simulator:
    """A scenario's timeline with a play head. Thread-safe: the reader thread renders while the API changes it."""

    def __init__(self, scenario: str = "demo", *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self.loop = True
        self.playing = True
        self.speed = 1.0
        self.live_only = False
        self.overrides: dict[str, Any] = {}
        self._settle: Optional[tuple[float, str, Any]] = None
        self._load(scenario)

    def _load(self, scenario: str) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario: {scenario}")
        self.scenario = scenario
        self._line: Timeline = timeline(scenario, DELAY)
        self._t = 0.0
        self._held: Optional[int] = None
        self._last = self._clock()

    # --- the play head ---

    def _advance(self) -> None:
        now = self._clock()
        if self.playing:
            self._t += (now - self._last) * self.speed
            duration = self._line.duration
            if self._t >= duration:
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
            if name == "v_toggle_landing_system":
                down = state["gear"] in ("DEPLOYED", "DEPLOYING")
                self.overrides["gear"] = "RETRACTING" if down else "DEPLOYING"
                self._settle = (self._clock() + GEAR_SECONDS, "gear", "RETRACTED" if down else "DEPLOYED")
            elif name == "v_vtol_toggle":
                return "OK"  # VTOL follows the gear here (the recordings show it moving with it).
            elif name == "v_lights":
                self.overrides["lights"] = not (state.get("lights") if state.get("lights") is not None else True)
            elif name == "v_ifcs_vector_decoupling_toggle":
                self.overrides["coupled"] = not state.get("coupled", True)
            elif name == "v_power_toggle":
                self.overrides["power"] = not state.get("power")
            elif name in POWER_ACTIONS:
                powered = set(POWER_ORDER if state.get("powered") is None else state["powered"])
                systems = POWER_ACTIONS[name]
                powered = powered - systems if systems <= powered else powered | systems
                self.overrides["powered"] = None if powered >= set(POWER_ORDER) else frozenset(powered)
            else:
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

    def seek(self, seconds: float) -> None:
        with self._lock:
            self._t = min(max(0.0, seconds), self._line.duration - 1e-6)
            self._held = None
            self._last = self._clock()

    def update(self, *, scenario: Optional[str] = None, playing: Optional[bool] = None, loop: Optional[bool] = None,
               speed: Optional[float] = None, live_only: Optional[bool] = None, beat: Optional[int] = None,
               seek: Optional[float] = None, pin: Optional[dict[str, Any]] = None,
               unpin: Optional[list[str]] = None, unpin_all: bool = False) -> None:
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
            if live_only is not None:
                self.live_only = live_only
            if seek is not None:
                self.seek(seek)
            if beat is not None:
                self.jump(beat)
            if unpin_all:
                self.overrides.clear()
            for key in unpin or ():
                self.overrides.pop(key, None)
            for key, value in (pin or {}).items():
                self.overrides[key] = _coerce(key, value)

    # --- what the controller shows ---

    def status(self) -> dict:
        state = self.state()
        with self._lock:
            index = self._beat_index()
            start, duration, item, _, _ = self._line.spans[index]
            progress = 1.0 if self._held == index else (self._t - start) / duration if duration else 1.0
            editable = {key: _jsonable(state[key]) for key in _KINDS if key in state}
            return {
                "scenario": self.scenario,
                "playing": self.playing,
                "loop": self.loop,
                "speed": self.speed,
                "live_only": self.live_only,
                "time": self._t,
                "duration": self._line.duration,
                "beat": index,
                "progress": min(max(progress, 0.0), 1.0),
                "state": editable,
                "overrides": {key: _jsonable(value) for key, value in self.overrides.items()},
            }


def _jsonable(value: Any) -> Any:
    if isinstance(value, frozenset):
        return sorted(value)
    return value


@lru_cache(maxsize=1)
def scenarios() -> list[dict]:
    """The catalog of situations in its order, with the beats of those that are built: what the controller offers
    (built, with recordings and a video handed over) and what is still to record."""
    result = []
    for entry in CATALOG:
        built = entry["id"] in SCENARIOS
        line = timeline(entry["id"], DELAY) if built else None
        result.append({
            "id": entry["id"],
            "view": entry["view"],
            "focuses": [focus or "" for focus in entry["focuses"]],
            "recordings": list(entry["recordings"]),
            "video": entry["video"],
            "playable": built and entry["video"] and bool(entry["recordings"]),
            "duration": line.duration if line else 0.0,
            "beats": [{"index": i, "label": item.label, "start": start, "duration": duration}
                      for i, (start, duration, item, _, _) in enumerate(line.spans)] if line else [],
        })
    return result


class SimulatedReader:
    """Stands in for reader.TelemetryReader: sends the simulator's frames to the service 20 times a second, as
    protobuf messages built the way the game's arrive, and takes the default Wingmen's game actions."""

    actions = tuple(SimpleNamespace(action_name=name, category="Simulator", holdable=False) for name in ACTIONS)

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
        if hold_ms:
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
        while not self._stop.is_set():
            try:
                message = ParseDict(_clamped(self._simulator.frame()), response_cls())
                sequence += 1
                message.header.sequence = sequence
                message.game.state = 3  # GAME_STATE_IN_GAME
                if not live:
                    self._on_state(reader.LIVE, None)
                    live = True
                self._on_message(message)
            except Exception as error:  # noqa: BLE001 - one bad frame, the simulation goes on
                self._on_error(error)
            self._stop.wait(1 / FRAMES_PER_SECOND)
        self._on_state(reader.STOPPED, None)


class SimulatorController:
    """The one simulator of this Core process and whether it feeds the telemetry service."""

    def __init__(self) -> None:
        self.simulator = Simulator()
        self.active = False

    def reader(self, on_message, on_state, on_error) -> SimulatedReader:
        return SimulatedReader(self.simulator, on_message, on_state, on_error)

    async def set_active(self, active: bool) -> None:
        from services.sc_telemetry.service import ScTelemetryService

        if active == self.active:
            return
        self.active = active
        await ScTelemetryService().simulate(self if active else None)

    async def follow_dev_mode(self, debug_mode: bool) -> None:
        """The simulator lives only in dev mode: switching dev mode off stops it and gives the game back."""
        if not debug_mode and self.active:
            await self.set_active(False)

    def status(self) -> dict:
        return {"active": self.active, **self.simulator.status(), "speeds": list(SPEEDS),
                "scenarios": scenarios(), "controls": CONTROLS}


controller = SimulatorController()
