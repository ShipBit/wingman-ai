"""Which mode and situation of the live telemetry fit what the player is doing, and which groups they show.

Two modes, because only these two have data of their own: on foot (vitals, surroundings, location) and in a
ship (flight, defense, power, fuel, quantum, weapons). A ground vehicle uses the ship mode: the game sends next
to nothing for one. Within a mode a situation shifts the weight to what the moment is about: in a ship combat,
quantum travel or take-off and landing; on foot an EVA, a fight or being downed. Mining, salvage, hauling,
racing and the like get no mode or situation of their own: the game sends no value that only they have.

Each mode and situation has a panel: the groups of the live view (live.GROUPS) in the order they matter, the first
one the frame can fill being the panel's main instrument. A group a panel does not name is of no use there and is
not shown; one the frame does not carry is skipped, and the next takes its place.

Only signals the live game has been seen sending decide (recordings in tests/star_citizen/sc_telemetry_fixtures):
- The mode follows the locomotion state and whether a vehicle is described. Seated without one, as for some 7 s
  after sitting down and before standing up, says nothing: the mode stays what it was.
- Combat: the hit or missile light at MAJOR in a ship, health falling on foot. The operator mode is no help:
  the game reports COMBAT for any ship in SCM. Combat stays a while after the last sign of it.
- Quantum: NAV mode (operator mode QUANTUM_NAVIGATION) or the drive travelling or cooling down.
- Landing: airborne with the gear down or moving, which covers both the approach and the take-off.
- EVA: the locomotion state. Downed: health at 0.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

MODES = ("on_foot", "ship")
SITUATIONS = {"on_foot": ("eva", "combat", "downed"), "ship": ("combat", "quantum", "landing")}

# (group, size) in the order they matter, for each mode without a situation (None) and with one. The first group the
# frame can fill is the panel's main instrument; the size is how a group shows anywhere else: regular, or compact
# for its short form.
PANELS: dict[str, dict[Optional[str], tuple[tuple[str, str], ...]]] = {
    "on_foot": {
        None: (("vitals", "regular"), ("contract", "regular"), ("location", "regular"), ("environment", "regular"),
               ("player", "compact")),
        "eva": (("environment", "regular"), ("vitals", "regular"), ("location", "compact")),
        "combat": (("vitals", "regular"), ("location", "compact"), ("environment", "compact")),
        "downed": (("vitals", "regular"), ("location", "compact")),
    },
    "ship": {
        None: (("defense", "regular"), ("flight", "regular"), ("altitude", "regular"), ("fuel", "regular"),
               ("contract", "compact"), ("power", "compact"), ("systems", "compact"), ("weapons", "regular"),
               ("assists", "compact"), ("location", "compact"), ("vitals", "compact")),
        "combat": (("defense", "regular"), ("weapons", "regular"), ("flight", "regular"), ("assists", "compact"),
                   ("systems", "regular"), ("power", "compact"), ("fuel", "regular"), ("vitals", "compact")),
        "quantum": (("quantum", "regular"), ("defense", "regular"), ("flight", "regular"), ("contract", "regular"),
                    ("fuel", "regular"), ("location", "regular"), ("systems", "compact")),
        "landing": (("altitude", "regular"), ("defense", "regular"), ("flight", "regular"), ("assists", "compact"),
                    ("fuel", "regular"), ("systems", "compact"), ("power", "compact")),
    },
}

SETTLE_SECONDS = 1.5
"""How long a new mode must hold before the panel follows."""
COMBAT_HOLD_SECONDS = 15.0


def _at(frame: dict, path: str):
    value = frame
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def detect_mode(frame: dict) -> Optional[str]:
    """on_foot or ship, from what this one frame shows; None when seated without a vehicle described."""
    locomotion = str(_at(frame, "actor.state.locomotion") or "")
    if locomotion.endswith(("ON_FOOT", "EVA")):
        return "on_foot"
    if _at(frame, "vehicle.state") or _at(frame, "weapons.weapons"):
        return "ship"
    if locomotion.endswith("SEATED"):
        return None
    return "on_foot"


def _lamp(frame: dict, name: str) -> str:
    return str(_at(frame, f"vehicle.state.annunciators.{name}") or "")


NO_GEAR = ("VEHICLE_TYPE_GRAVLEV",)
"""Vehicle types whose gear is not the pilot's to work: a hover bike lowers and raises it by itself with its height
above the ground, so every hop would look like a landing."""


def _self_gear(frame: dict) -> bool:
    return str(_at(frame, "vehicle.state.type") or "") in NO_GEAR


def _health(frame: dict) -> Optional[float]:
    health = _at(frame, "actor.vitals.health")
    return float(health.get("current") or 0.0) if isinstance(health, dict) else None


ACTIVITIES = ("downed", "under_fire", "eva", "seated", "on_foot", "powered_down", "missile_inbound", "taking_hits",
              "combat", "quantum_travel", "quantum_cooldown", "quantum_spooling", "nav_mode", "landed", "landing",
              "taking_off", "flying", "hovering")
"""What the player is doing, finer than mode and situation: for the cockpit to show, not to switch on. The
order is the priority: the first that fits a frame wins."""


def activity(frame: dict, state: "Situation") -> Optional[str]:
    """What the player is doing right now, in one word of ACTIVITIES, from this frame and the tracked state;
    None before the first frame or while seated without a ship described."""
    if not frame or state.mode is None:
        return None
    locomotion = str(_at(frame, "actor.state.locomotion") or "")
    if state.mode == "on_foot":
        if state.situation == "downed":
            return "downed"
        if state.situation == "combat":
            return "under_fire"
        if locomotion.endswith("EVA"):
            return "eva"
        return "seated" if locomotion.endswith("SEATED") else "on_foot"
    vehicle = _at(frame, "vehicle.state")
    if not isinstance(vehicle, dict):
        return None
    power = vehicle.get("power")
    if isinstance(power, dict) and power and not any(power.values()):
        return "powered_down"
    if state.situation == "combat":
        if "MAJOR" in _lamp(frame, "misl"):
            return "missile_inbound"
        return "taking_hits" if "MAJOR" in _lamp(frame, "hit") else "combat"
    quantum = str(_at(frame, "vehicle.state.quantum_travel.state") or "")
    if quantum.endswith("TRAVELING"):
        return "quantum_travel"
    if quantum.endswith("COOLDOWN"):
        return "quantum_cooldown"
    if quantum.endswith("ALIGNING"):
        return "quantum_spooling"
    if str(_at(frame, "actor.state.operator_mode") or "").endswith("QUANTUM_NAVIGATION"):
        return "nav_mode"
    flight = _at(frame, "vehicle.state.flight.state") or {}
    if flight.get("is_landed"):
        return "landed"
    if state.situation == "landing":
        climb = _at(frame, "vehicle.state.flight.instruments.vertical_speed_indicator") or 0.0
        return "taking_off" if climb > 0.5 else "landing"
    speed = _at(frame, "vehicle.state.flight.instruments.speed") or 0.0
    return "flying" if speed > 1.0 else "hovering"


@dataclass
class Situation:
    mode: Optional[str] = None
    situation: Optional[str] = None


class SituationTracker:
    """Follows the detection over time: a mode counts once it held for SETTLE_SECONDS, combat lasts
    COMBAT_HOLD_SECONDS after the last sign of it."""

    def __init__(self) -> None:
        self.state = Situation()
        self._candidate: Optional[str] = None
        self._since = 0.0
        self._combat_until = 0.0
        self._health: Optional[float] = None

    def reset(self) -> None:
        self.__init__()

    def update(self, frame: dict, t: float) -> Situation:
        mode = detect_mode(frame) or self.state.mode or "on_foot"
        if self.state.mode is None or mode == self.state.mode:
            self.state.mode = mode
            self._candidate = None
        elif mode != self._candidate:
            self._candidate, self._since = mode, t
        elif t - self._since >= SETTLE_SECONDS:
            self.state.mode = mode
            self._candidate = None
            self._combat_until = 0.0
        self.state.situation = self._situation(frame, t)
        return self.state

    def _situation(self, frame: dict, t: float) -> Optional[str]:
        health = _health(frame)
        hurt = health is not None and self._health is not None and health < self._health - 0.5
        self._health = health
        if self.state.mode == "on_foot":
            if health is not None and health <= 0.0:
                return "downed"
            if hurt:
                self._combat_until = t + COMBAT_HOLD_SECONDS
            if t < self._combat_until:
                return "combat"
            locomotion = str(_at(frame, "actor.state.locomotion") or "")
            return "eva" if locomotion.endswith("EVA") else None
        operator = str(_at(frame, "actor.state.operator_mode") or "")
        if any("MAJOR" in _lamp(frame, name) for name in ("hit", "misl")) or operator.endswith(("TURRET", "MISSILE")):
            self._combat_until = t + COMBAT_HOLD_SECONDS
        if t < self._combat_until:
            return "combat"
        quantum = str(_at(frame, "vehicle.state.quantum_travel.state") or "")
        if operator.endswith("QUANTUM_NAVIGATION") or quantum.endswith(("TRAVELING", "COOLDOWN")):
            return "quantum"
        flight = _at(frame, "vehicle.state.flight.state") or {}
        gear = str(flight.get("gear") or "")
        if "vehicle" in frame and not _self_gear(frame) and not flight.get("is_landed") and gear.endswith(
                ("DEPLOYED", "DEPLOYING", "RETRACTING")):
            return "landing"
        return None


def panels() -> list[dict]:
    """Every panel as data, for the client: mode, situation (None for the mode's own) and its groups in order."""
    return [
        {"mode": mode, "situation": situation, "groups": [{"group": group, "size": size} for group, size in slots]}
        for mode, situations in PANELS.items() for situation, slots in situations.items()
    ]
