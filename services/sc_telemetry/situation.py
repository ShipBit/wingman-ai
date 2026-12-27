"""Which mode and situation of the live telemetry fit what the player is doing, and which groups they show.

Four modes, one for each seat the game describes differently: on foot (vitals, surroundings, location), in a ship's
pilot seat (flight, defense, power, fuel, quantum, weapons), in a turret (the ship's weapons and defense, no flight
of one's own) and in a ground vehicle (a hover bike or a rover: speed, heading, little else). Within a mode a
situation is a moment that needs a layout of its own: a fight on foot; a fight, quantum travel or take-off and
landing in a ship. Turret and ground vehicle have none. Everything finer (an EVA, being dead or downed,
suffocating, the place, being targeted, gunning) is an activity: shown in the cockpit, switching nothing.

Each mode and situation has a panel: the groups of the live view (live.GROUPS) in the order they matter, the first
one the frame can fill being the panel's main instrument. A group a panel does not name is of no use there and is
not shown; one the frame does not carry is skipped, and the next takes its place.

Only signals the live game has been seen sending decide (recordings in tests/star_citizen/sc_telemetry_fixtures and
a two-hour annotated session of build 5.0.205, December 2026):
- The mode follows the locomotion state, the seat and the vehicle type. A turret seat (the seat's name says
  Turret) or the gunner role is the turret; the crew role in the pilot's own seat is the remote turret of a small
  ship. GRAVLEV (hover bikes), GROUND and BOAT vehicles are ground vehicles, and so is a seat with weapons but no
  vehicle described (rovers before 5.0) or one whose name is a rover's (ground_seats.py). Seated without any of that, as for some 7 s after sitting down and before
  standing up, says nothing: the mode stays what it was.
- Combat in a ship: the hit, missile or radar light at MAJOR (hits, a missile, an enemy that has the ship targeted), or the
  missile operator mode held for MISSILE_HOLD_SECONDS. Switching NAV to SCM passes through the missile mode for a
  frame or two, so a short visit is no fight. The COMBAT operator mode is no help: the game reports it for any ship
  in SCM. NPC kills are only in the Game.log (`<Vehicle Destroyed>`), which has no rule for them yet.
- Combat on foot: health falling while the air can be breathed or the oxygen lasts. Health lost to a vacuum is
  suffocation, an activity. A fight without damage sends nothing: the telemetry has no on-foot weapon.
- Quantum: NAV mode (operator mode QUANTUM_NAVIGATION with the master mode in NAV, not SCM: a ship whose shields
  overheated reported it in SCM) or the drive travelling or cooling down.
- Landing: airborne with the gear down or moving, which covers both the approach and the take-off.
- Dead: health at 0 (proto3 leaves the field out) or the game's ACTOR_DEAD event. Downed only with the Game.log's
  "Incapacitated" notification (mark_downed). In Core the event handler (handler.py) decides this, with its holds
  and its respawn rules, and the service hands its verdict to update() as `life`, so the cockpit, the skills and the
  Wingmen's events always agree; the tracker's own reading is for the simulator and the preview, which run without
  a handler. The game's own ACTOR_DOWNED event says nothing: it came with a ship
  destroyed around its pilot, which the Game.log logged as `[ActorState] Dead`, and ACTOR_DEAD came 17 s after an
  on-foot death. Both deaths of the session showed health 0 and no Incapacitated notification.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from services.sc_telemetry.ground_seats import ground_vehicle_of

_OWN = object()
"""update() without `life`: the tracker reads death and being downed itself."""

MODES = ("on_foot", "ship", "turret", "ground_vehicle")
SITUATIONS: dict[str, tuple[str, ...]] = {
    "on_foot": ("combat",),
    "ship": ("combat", "quantum", "landing"),
    "turret": (),
    "ground_vehicle": (),
}

# (group, size) in the order they matter, for each mode without a situation (None) and with one. The first group the
# frame can fill is the panel's main instrument; the size is how a group shows anywhere else: regular, or compact
# for its short form.
PANELS: dict[str, dict[Optional[str], tuple[tuple[str, str], ...]]] = {
    "on_foot": {
        None: (("vitals", "regular"), ("contract", "regular"), ("location", "regular"), ("environment", "regular"),
               ("player", "compact")),
        "combat": (("vitals", "regular"), ("location", "compact"), ("environment", "compact")),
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
    "turret": {
        None: (("weapons", "regular"), ("defense", "regular"), ("systems", "compact"), ("power", "compact"),
               ("vitals", "compact"), ("location", "compact")),
    },
    "ground_vehicle": {
        None: (("flight", "regular"), ("vitals", "regular"), ("location", "regular"), ("fuel", "compact"),
               ("power", "compact"), ("environment", "compact"), ("contract", "compact")),
    },
}

SETTLE_SECONDS = 1.5
"""How long a new mode must hold before the panel follows."""
COMBAT_HOLD_SECONDS = 15.0
MISSILE_HOLD_SECONDS = 2.0
"""The missile operator mode counts as a fight once it held this long: NAV to SCM passes through it for one or two
frames (five times in the December session)."""
MASTER_SWITCH_SECONDS = 3.0
"""Nor does the missile mode count this soon after the master mode changed."""
SUFFOCATING_HOLD_SECONDS = 5.0
DOWNED_HINT_SECONDS = 10.0
"""A downed notice from the Game.log counts for health that reaches 0 this long before or after it."""

GROUND_TYPES = ("VEHICLE_TYPE_GRAVLEV", "VEHICLE_TYPE_GROUND", "VEHICLE_TYPE_BOAT")
"""Vehicle types of the ground-vehicle mode. A hover bike also lowers and raises its gear by itself with its
height above the ground, so every hop would look like a landing."""


def _at(frame: dict, path: str):
    value = frame
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _turret_seat(frame: dict) -> bool:
    """The gunner role or a turret seat; the crew role in the pilot's seat is a small ship's remote turret."""
    role = str(_at(frame, "actor.state.crew_role") or "")
    seat = str(_at(frame, "actor.state.seat_name") or "").lower()
    if role.endswith("GUNNER") or "turret" in seat:
        return True
    return role.endswith("_CREW") and "seat_pilot" in seat and bool(_at(frame, "vehicle.state"))


def detect_mode(frame: dict) -> Optional[str]:
    """The mode this one frame shows; None when seated without a vehicle or a turret seat described."""
    locomotion = str(_at(frame, "actor.state.locomotion") or "")
    if locomotion.endswith(("ON_FOOT", "EVA")):
        return "on_foot"
    if locomotion.endswith("SEATED") and _turret_seat(frame):
        return "turret"
    vehicle = _at(frame, "vehicle.state")
    if vehicle:
        return "ground_vehicle" if str(vehicle.get("type") or "") in GROUND_TYPES else "ship"
    if locomotion.endswith("SEATED") and ground_vehicle_of(_at(frame, "actor.state.seat_name")):
        return "ground_vehicle"
    if _at(frame, "weapons.weapons"):
        return "ground_vehicle"
    if locomotion.endswith("SEATED"):
        return None
    return "on_foot"


def _lamp(frame: dict, name: str) -> str:
    return str(_at(frame, f"vehicle.state.annunciators.{name}") or "")


def _health(frame: dict) -> Optional[float]:
    """Current health; 0 when the game sends the maximum without it (proto3 leaves a 0 out); None without either."""
    health = _at(frame, "actor.vitals.health")
    return float(health.get("current") or 0.0) if isinstance(health, dict) and health.get("max") else None


def _game_events(frame: dict) -> set[str]:
    events = _at(frame, "events.events") or []
    return {str(event.get("type") or "") for event in events if isinstance(event, dict)}


def _breathable(frame: dict) -> Optional[bool]:
    """None without the surroundings; proto3 leaves a false out, so a missing flag next to them is False."""
    environment = _at(frame, "actor.environment")
    return bool(environment.get("breathable_atmosphere")) if isinstance(environment, dict) and environment else None


def _airless(frame: dict) -> bool:
    """Air that cannot be breathed and oxygen running out: health lost now is suffocation, not a fight."""
    if _breathable(frame) is not False:
        return False
    oxygen = _at(frame, "actor.vitals.oxygen")
    if not isinstance(oxygen, dict) or not oxygen.get("max"):
        return True
    return float(oxygen.get("current") or 0.0) / float(oxygen["max"]) < 0.3


ACTIVITIES = (
    # on foot
    "dead", "downed", "suffocating", "under_fire", "eva", "out_of_breath", "injured", "seated",
    "vacuum_with_gravity", "indoors", "outdoors", "on_foot",
    # ship, turret, ground vehicle
    "powered_down", "missile_inbound", "taking_hits", "weapons_lock", "combat", "quantum_travel", "quantum_cooldown",
    "quantum_spooling", "atmospheric_entry", "nav_mode", "in_hangar", "landed", "landing", "taking_off", "flying",
    "hovering", "gunner", "remote_turret", "riding", "parked",
)
"""What the player is doing, finer than mode and situation: for the cockpit to show, not to switch on. Within a
mode the order is the priority: the first that fits a frame wins."""

OUT_OF_BREATH_BPM = 140.0
"""Resting is about 60; sprinting reached 172 in the December session."""
ENTRY_ABOVE_M = 3000.0
"""Above the ground, for atmospheric_entry: higher than a flight over a city goes."""
HABITAT_TEMPERATURE = 21.0
"""What the game sends inside every station, base and ship habitat: exactly 21 °C at about one atmosphere."""


def _place(frame: dict) -> Optional[str]:
    """indoors, outdoors or vacuum_with_gravity on foot, from the surroundings; None when it cannot tell."""
    breathable = _breathable(frame)
    if breathable is None:
        return None
    temperature = _at(frame, "actor.environment.external_temperature")
    pressure = float(_at(frame, "actor.vitals.pressure") or 0.0)
    gravity = float(_at(frame, "actor.vitals.gravity") or 0.0)
    if not breathable:
        return "vacuum_with_gravity" if pressure < 0.1 and gravity > 0.1 else None
    if temperature is None:
        return None
    if abs(float(temperature) - HABITAT_TEMPERATURE) < 0.1 and 0.9 <= pressure <= 1.1:
        return "indoors"
    return "outdoors" if pressure > 0.5 else None


def _on_foot_activity(frame: dict, state: "Situation") -> str:
    locomotion = str(_at(frame, "actor.state.locomotion") or "")
    if state.life:
        return state.life
    if state.suffocating:
        return "suffocating"
    if state.situation == "combat":
        return "under_fire"
    if locomotion.endswith("EVA"):
        return "eva"
    if float(_at(frame, "actor.vitals.heart_rate") or 0.0) > OUT_OF_BREATH_BPM:
        return "out_of_breath"
    health_max = _at(frame, "actor.vitals.health.max")
    if health_max is not None and 0 < float(health_max) < 99.5:
        return "injured"  # an untreated injury lowers the maximum (95.2 and 90.6 with arm injuries)
    if locomotion.endswith("SEATED"):
        return "seated"
    return _place(frame) or "on_foot"


def activity(frame: dict, state: "Situation") -> Optional[str]:
    """What the player is doing right now, in one word of ACTIVITIES, from this frame and the tracked state;
    None before the first frame or while seated without a vehicle described."""
    if not frame or state.mode is None:
        return None
    if state.mode == "on_foot" or state.life:
        return _on_foot_activity(frame, state)
    vehicle = _at(frame, "vehicle.state")
    if state.mode == "turret":
        if isinstance(vehicle, dict):
            if "MAJOR" in _lamp(frame, "misl"):
                return "missile_inbound"
            if "MAJOR" in _lamp(frame, "hit"):
                return "taking_hits"
            if "MAJOR" in _lamp(frame, "radr"):
                return "weapons_lock"
        seat = str(_at(frame, "actor.state.seat_name") or "").lower()
        return "remote_turret" if "seat_pilot" in seat else "gunner"
    if not isinstance(vehicle, dict):
        return "riding" if state.mode == "ground_vehicle" and _at(frame, "weapons.weapons") else None
    power = vehicle.get("power")
    if isinstance(power, dict) and power and not any(power.values()):
        return "powered_down"
    speed = _at(frame, "vehicle.state.flight.instruments.speed") or 0.0
    if state.mode == "ground_vehicle":
        return "riding" if speed > 1.0 else "parked"
    if state.situation == "combat":
        if "MAJOR" in _lamp(frame, "misl"):
            return "missile_inbound"
        if "MAJOR" in _lamp(frame, "hit"):
            return "taking_hits"
        return "weapons_lock" if "MAJOR" in _lamp(frame, "radr") else "combat"
    quantum = str(_at(frame, "vehicle.state.quantum_travel.state") or "")
    if quantum.endswith("TRAVELING"):
        return "quantum_travel"
    if quantum.endswith("COOLDOWN"):
        return "quantum_cooldown"
    if quantum.endswith("ALIGNING"):
        return "quantum_spooling"
    flight = _at(frame, "vehicle.state.flight.state") or {}
    instruments = _at(frame, "vehicle.state.flight.instruments") or {}
    altitude = instruments.get("altitude")
    climb = instruments.get("vertical_speed_indicator") or 0.0
    # The altitude is there only inside a planet's frame: kilometres up and sinking fast is the way in (from 49 km
    # at up to 700 m/s in the December session).
    above = instruments.get("radar_altitude", altitude)
    if (not flight.get("is_landed") and altitude is not None and altitude < 1e30 and above is not None
            and ENTRY_ABOVE_M < above < 1e30 and climb < -20.0):
        return "atmospheric_entry"
    if state.situation == "quantum":
        return "nav_mode"
    if flight.get("is_landed"):
        # A hangar or a pressurised bay: sea-level air outside any planet's frame.
        density = instruments.get("atmospheric_density") or 0.0
        return "in_hangar" if density > 1.1 and altitude is None else "landed"
    if state.situation == "landing":
        return "taking_off" if climb > 0.5 else "landing"
    return "flying" if speed > 1.0 else "hovering"


@dataclass
class Situation:
    mode: Optional[str] = None
    situation: Optional[str] = None
    life: Optional[str] = None
    """dead or downed while the player is out; None otherwise."""
    suffocating: bool = False
    """Losing health to air that cannot be breathed."""


class SituationTracker:
    """Follows the detection over time: a mode counts once it held for SETTLE_SECONDS, combat lasts
    COMBAT_HOLD_SECONDS after the last sign of it."""

    def __init__(self) -> None:
        self.state = Situation()
        self._candidate: Optional[str] = None
        self._since = 0.0
        self._combat_until = 0.0
        self._suffocating_until = 0.0
        self._health: Optional[float] = None
        self._missile_since: Optional[float] = None
        self._master: Optional[str] = None
        self._master_changed = -1e9
        self._downed_hint = -1e9
        self._last_t = 0.0

    def reset(self) -> None:
        self.__init__()

    def mark_downed(self, t: Optional[float] = None) -> None:
        """The game said the player is incapacitated (the Game.log's notification): health at 0 near this time
        is being downed, not dead."""
        self._downed_hint = self._last_t if t is None else t
        if self.state.life == "dead" and abs(self._downed_hint - self._last_t) <= DOWNED_HINT_SECONDS:
            self.state.life = "downed"

    def update(self, frame: dict, t: float, life=_OWN) -> Situation:
        """`life`: dead, downed or None as someone else decided it (the service passes the event handler's
        verdict, life_of); left out, the tracker reads it from the frame."""
        self._last_t = t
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
            self._missile_since = None
        self.state.life = self._life(frame, t) if life is _OWN else life
        self.state.situation = self._situation(frame, t)
        self.state.suffocating = self.state.life is None and t < self._suffocating_until
        return self.state

    def activity(self, frame: dict) -> Optional[str]:
        return activity(frame, self.state)

    def _life(self, frame: dict, t: float) -> Optional[str]:
        if any(event.endswith("ACTOR_DEAD") for event in _game_events(frame)):
            return "dead"  # also after being downed: bled out or gave up
        health = _health(frame)
        if health is None:
            return self.state.life  # a respawn sends no player for a frame
        if health > 0.0:
            return None
        if self.state.life:
            return self.state.life
        return "downed" if abs(t - self._downed_hint) <= DOWNED_HINT_SECONDS else "dead"

    def _situation(self, frame: dict, t: float) -> Optional[str]:
        health = _health(frame)
        # Against the last health that counted, not the last frame's: a slow drain is still a loss.
        hurt = health is not None and self._health is not None and health < self._health - 0.5
        if health is not None and (hurt or self._health is None or health > self._health):
            self._health = health
        if self.state.life:
            self._combat_until = self._suffocating_until = 0.0
            return None
        mode = self.state.mode
        if mode == "on_foot":
            # Still losing a little once the helmet is back on, the air flickering between breathable and not
            # and the oxygen climbing: the same suffocation.
            if hurt and (_airless(frame) or t < self._suffocating_until):
                self._suffocating_until = t + SUFFOCATING_HOLD_SECONDS
            elif hurt:
                self._combat_until = t + COMBAT_HOLD_SECONDS
            return "combat" if t < self._combat_until else None
        if mode != "ship":
            return None
        master = str(_at(frame, "vehicle.state.master_mode.mode") or "")
        if master != self._master:
            if self._master is not None:
                self._master_changed = t
            self._master = master
        operator = str(_at(frame, "actor.state.operator_mode") or "")
        if operator.endswith(("TURRET", "MISSILE")):
            if self._missile_since is None:
                self._missile_since = t
        else:
            self._missile_since = None
        arming = (self._missile_since is not None and t - self._missile_since >= MISSILE_HOLD_SECONDS
                  and self._missile_since - self._master_changed > MASTER_SWITCH_SECONDS)
        if any("MAJOR" in _lamp(frame, name) for name in ("hit", "misl", "radr")) or arming:
            self._combat_until = t + COMBAT_HOLD_SECONDS
        if t < self._combat_until:
            return "combat"
        quantum = str(_at(frame, "vehicle.state.quantum_travel.state") or "")
        if (operator.endswith("QUANTUM_NAVIGATION") and not master.endswith("SCM")) or quantum.endswith(
                ("TRAVELING", "COOLDOWN")):
            return "quantum"
        flight = _at(frame, "vehicle.state.flight.state") or {}
        gear = str(flight.get("gear") or "")
        if "vehicle" in frame and not flight.get("is_landed") and gear.endswith(
                ("DEPLOYED", "DEPLOYING", "RETRACTING")):
            return "landing"
        return None


def life_of(handler_state: dict) -> Optional[str]:
    """dead, downed or None from the event handler's state (handler.py: derived player_down and player_dead)."""
    derived = (handler_state or {}).get("derived") or {}
    if not derived.get("player_down"):
        return None
    return "dead" if derived.get("player_dead") else "downed"


def panels() -> list[dict]:
    """Every panel as data, for the client: mode, situation (None for the mode's own) and its groups in order."""
    return [
        {"mode": mode, "situation": situation, "groups": [{"group": group, "size": size} for group, size in slots]}
        for mode, situations in PANELS.items() for situation, slots in situations.items()
    ]
