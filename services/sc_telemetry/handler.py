"""The Handler: turns the stream of normalised frames into a smoothed state and debounced events.

It applies the quirk rules from the field-test report once, so no skill has to repeat them:
heading only inside a planet frame and outside jumps, EVA flicker smoothed, settings and lights debounced, death
from health alone (downed only when the Game.log says so), countermeasure burst size learnt, a new vehicle starts a
fresh silent baseline.
"""
from __future__ import annotations

import copy
from collections import deque
from dataclasses import dataclass

from services.sc_telemetry.events import BASELINE, BY_ID, TelemetryEvent, make_event
from services.sc_telemetry.ground_seats import ground_vehicle_of
from services.sc_telemetry.normalize import normalize

GEAR_DOWN = frozenset({"deploying", "deployed", "retracting"})
"""No proximity warning with the gear down or moving: landing is meant to be close (user, 2026-10-30)."""

def _weightless(g: float) -> bool:
    """The g meter reads 0 in a quantum jump; a little slack in case a patch adds noise."""
    return abs(g) < 0.05


@dataclass(frozen=True)
class Thresholds:
    health_low: float = 0.30
    oxygen_low: float = 0.20
    hunger_low: float = 0.25
    thirst_low: float = 0.25
    countermeasure_bursts: int = 3
    """'Low' means this many bursts or fewer are left."""
    hydrogen_low: float = 0.15
    shields_low: float = 0.25
    shields_rearm: float = 0.4


ENGINES_START_S = 10.0
"""Engines that are off this soon after the powerplant came on are still starting, not offline: a Terrapin's came
on 1.65 s after it (capture 2026-12-19), and a pilot switching them on by hand took 6 to 7 s three times
(capture 2026-12-20)."""

JUMP_ABORTED_ETA_S = 5.0
"""A jump that ends with more than this left to go was cut short. Four real arrivals ended with 0.03 s or less,
the one the pilot broke off with 407 s (capture 2026-12-20)."""

NO_GEAR = frozenset({"gravlev", "ground", "boat"})
"""Vehicle types whose gear is not the pilot's to work and that never really land: a hover bike lowers and raises
its gear by itself with its height above the ground, so every hop would be a landing and a take-off (eight of them
in five rides, capture 2026-12-20). The type is the game's own, so no list of bikes is kept."""

SETTLING_S = 30.0
"""A ship that has just set down can tip or slide, on a rock for longer than the hold of a second, and the game
then says it is in the air."""

UP_AGAIN_S = 5.0
"""So this soon after a landing it has taken off only once it stayed up this long. The real take-offs of a two-hour
session, one of them 11 s after the landing, all stayed up for more than 12 s (capture 2026-12-20)."""

DEATH_AFTER_S = 3.0
"""Health at 0 this long is a death, unless the Game.log's Incapacitated notice came near it (mark_downed): both
deaths of a two-hour session (a ship shot down around its pilot, a fight on foot) showed health 0 and no such
notice, and the game's own ACTOR_DOWNED event came with the first of them (capture 2026-12-20). The wait gives the
log line time to arrive."""
DOWNED_HINT_S = 10.0


class _Hold:
    """A boolean that only counts as changed after it has held the new value for a while."""

    def __init__(self, on_s: float, off_s: float = 0.0) -> None:
        self.on_s, self.off_s = on_s, off_s
        self.value = False
        self._pending: bool | None = None
        self._since = 0.0

    def reset(self, value: bool | None) -> None:
        self.value, self._pending = value, None

    def update(self, raw: bool | None, t: float) -> bool | None:
        """The confirmed new value when it just changed, otherwise None."""
        # Missing readings interrupt the hold. The first known sample sets a silent baseline.
        if self.value is None:
            self.reset(raw)
            return None
        if raw is None or raw == self.value:
            self._pending = None
            return None
        if self._pending != raw:
            self._pending, self._since = raw, t
        if t - self._since >= (self.on_s if raw else self.off_s):
            self.value, self._pending = raw, None
            return raw
        return None


def _shields_off(vehicle: dict) -> bool:
    """Switched off, by the pilot, a master mode or a power cut, and not shot down: the generators have no power
    or the shield light is out. The level then drains to nothing on its own (PTU capture, 2026-12-18), while
    shields that were shot down keep their generators running and show the light at MAJOR."""
    if vehicle["lights"]["shld"] == "off":
        return True
    # The generator flag is trusted only next to the shield level: both came with Star Citizen 5.0.
    return vehicle["shields"] is not None and vehicle["power_sent"] and not vehicle["power"]["shield_generators"]


def _ship_readings(vehicle: dict) -> tuple[bool | None, bool | None, bool | None]:
    power = vehicle["power"]
    powered = power["powerplants"] if vehicle["power_sent"] else None
    engines_off = powered and not power["engines"]
    shields, light = vehicle["shields"], vehicle["lights"]["shld"]
    if _shields_off(vehicle):
        down = None
    elif shields is not None:
        down = shields["level"] <= 0
    elif light == "unspecified" or light.startswith("unknown_"):
        down = None
    else:
        down = light == "major_on"
    return powered, engines_off, down


class Handler:
    def __init__(self, events=None) -> None:
        self.config = events.config if events else BASELINE
        self.specs = events.specs if events else BY_ID
        self.thresholds = Thresholds(**self.config["thresholds"])
        self.timing = self.config["timing"]
        self._state: dict | None = None
        self._locomotion = "unspecified"
        self._locomotion_pending: tuple[str, float] | None = None
        self._vehicle_key: str | None = None
        """The vehicle of the current seat; None while not in one, so re-entering takes a fresh baseline."""
        self._last_vehicle_name: str | None = None
        """The last vehicle seen at all, for 'vehicle_changed'."""
        self._holds = self._ship_holds()
        self._player_holds = {"down": _Hold(DEATH_AFTER_S), "breathless": _Hold(2.0, 2.0)}
        self._downed_hint = -1e9
        """When the Game.log last said the player is incapacitated."""
        self._context = {}
        self._player_seen = False
        self._first_frame_t: float | None = None
        self._seat_without_vehicle: tuple[str, float] | None = None
        """(seat, since) while seated with no vehicle frame."""
        self._ground_vehicle: str | None = None
        self._spikes: deque[tuple[float, str]] = deque()
        self._dead = False
        """Health reached 0 and stayed there (dead or downed); only a return to RESPAWN_HEALTH clears it."""
        self._died = False
        """Of those, a death rather than being downed."""
        self._armed: dict[str, bool] = {}
        self._gear = self._vtol = None
        self._shields_starting = False
        """Switched off and not yet charged again: empty shields are then a start-up, not a loss."""
        self._powered_since: float | None = None
        """When the powerplant was first seen on; None while it is off."""
        self._jump_eta = 0.0
        """Seconds to go in the latest frame of a quantum jump."""
        self._landed_at: float | None = None
        """When this ship was last seen to land; None since it was boarded."""
        self._cm: dict[str, dict] = {}
        self._uec: int | None = None
        self._uec_pending: tuple[int, float] | None = None
        """(balance before the change, time of the latest change)"""

    def _ship_holds(self) -> dict[str, _Hold]:
        return {key: _Hold(*seconds) for key, seconds in self.config["holds"].items()}

    @property
    def state(self) -> dict:
        """The latest smoothed state (a copy: callers may keep it)."""
        return copy.deepcopy(self._state) if self._state else {}

    @property
    def latest(self) -> dict | None:
        """The latest state itself, without a copy. `update` builds a new one per frame and never changes it
        afterwards, so a reader may hold it; it must not change it."""
        return self._state

    # --- per frame --------------------------------------------------------------------------------------------

    def update(self, frame: dict, t: float, thresholds: Thresholds | None = None) -> list[TelemetryEvent]:
        """Every event of this frame. Cooldowns are the business of whoever reacts to them."""
        thresholds = thresholds or self.thresholds
        state = normalize(frame)
        fired: list[TelemetryEvent] = []
        player = state["player"]
        actor = frame.get("actor", {}).get("state")
        if actor is None:
            # A respawn sends no player for a moment with the game still running: the place before it stays the
            # one to compare with. Only outside the game world does the next session start fresh.
            if (frame.get("game") or {}).get("state") != "GAME_STATE_IN_GAME":
                self._context.clear()
        else:
            location = actor.get("location", {})
            hierarchy = location.get("hierarchy", [])
            # In a quantum jump the game names only the star system: that is no arrival there.
            travel = ((frame.get("vehicle") or {}).get("state") or {}).get("quantum_travel") or {}
            jumping = travel.get("state") == "QUANTUM_TRAVEL_STATE_TRAVELING"
            current = {
                "location": ("place", hierarchy[-1].get("display_name") if hierarchy and not jumping else None),
                "jurisdiction": ("place", location.get("jurisdiction", {}).get("display_name")),
                "crime_stat": ("rating", actor.get("crime_stat", 0)),
            }
            contract = actor.get("tracked_contract", {})
            if "details" in contract or not contract.get("revision"):
                current["objective"] = ("objective", contract.get("details", {}).get("current_objective", {}).get("text"))
            # The context keeps the last value that was set: a gap without one ("not set outside any jurisdiction")
            # does not count as a change, but Hurston, nothing, then Crusader is one. The first sample is the
            # baseline and fires nothing.
            for key, (field, value) in current.items():
                if key not in self._context:
                    self._context[key] = value
                    continue
                if value is None:
                    continue
                previous = self._context[key]
                if previous is not None and previous != value:
                    fired.append(self._event(key + "_changed", t, **{field: value}))
                self._context[key] = value
        if player is not None:
            player["locomotion"] = self._smooth_locomotion(player["locomotion"], t)
            fired += self._player_events(player, t, thresholds)
        if self._dead and not self._died and "actor_dead" in state["game_events"]:
            # Downed, then the game's own word that the player died (bled out, or gave up): 17 s after the health
            # reached 0 in a capture of 2026-12-20.
            self._died = True
            fired.append(self._event("player_died", t))
        if self._first_frame_t is None:
            self._first_frame_t = t
        if state["vehicle"] is not None:
            fired += self._vehicle_events(state, t, thresholds)
            self._seat_without_vehicle = None
            self._ground_vehicle = None
        else:
            self._vehicle_key = None
            fired += self._ground_vehicle_events(player, t)
        if state["weapons"] is not None:
            fired += self._countermeasure_events(state["weapons"], t, thresholds)
        state["derived"]["in_jump"] = self._holds["jump"].value if state["vehicle"] else False
        state["derived"]["heading_valid"] = state["derived"]["heading_valid"] and not state["derived"]["in_jump"]
        state["derived"]["player_down"] = self._dead
        state["derived"]["player_dead"] = self._dead and self._died
        if state["weapons"] is not None:
            state["weapons"]["countermeasures"] = {
                kind: {"count": count, "burst": self._cm.get(kind, {}).get("burst", 0)}
                for kind, count in state["weapons"]["countermeasures"].items()
            }
        self._state = state
        return fired

    def holding(self, name: str) -> bool:
        """Whether a ship hold (events.json "holds": shields_down, lock, hit, prox, ...) holds right now, with the
        same smoothing its events have: for the cockpit's alerts, which must agree with the events."""
        hold = self._holds.get(name)
        return bool(hold and hold.value)

    def mark_downed(self, t: float) -> None:
        """The Game.log said the player is incapacitated: health at 0 near this time is being downed, not dead."""
        self._downed_hint = t

    def _event(self, event_id: str, t: float, **data) -> TelemetryEvent:
        return make_event(event_id, t, specs=self.specs, **data)

    # --- player -------------------------------------------------------------------------------------------------

    def _smooth_locomotion(self, raw: str, t: float) -> str:
        """On foot <-> EVA flickers many times a second at a ship's door; other changes are taken at once."""
        if raw == self._locomotion:
            self._locomotion_pending = None
            return raw
        if {raw, self._locomotion} <= {"on_foot", "eva"}:
            if self._locomotion_pending is None or self._locomotion_pending[0] != raw:
                self._locomotion_pending = (raw, t)
            if t - self._locomotion_pending[1] < self.timing["EVA_STABLE_S"]:
                return self._locomotion
        self._locomotion, self._locomotion_pending = raw, None
        return raw

    def _crossed_below(self, key: str, value: float, limit: float) -> bool:
        """True once when value drops below limit; re-armed when it is back above."""
        armed = self._armed.get(key, value >= limit)
        if value >= limit:
            self._armed[key] = True
            return False
        self._armed[key] = False
        return armed

    def _player_events(self, player: dict, t: float, thresholds: Thresholds) -> list[TelemetryEvent]:
        fired = []
        if not self._player_seen:
            # The first frame (start, or reconnecting mid-session) is the baseline: no event for a state that
            # was already there.
            self._player_seen = True
            self._player_holds["breathless"].reset(player["environment_known"] and not player["breathable"])
            self._armed["exhausted"] = player["heart_rate"] < self.timing["RECOVERED_BPM"]
        health = player["health_fraction"] if player["health_max"] > 0 else None
        if health is not None:
            if self._player_holds["down"].update(health <= 0.0, t):
                self._dead = True
                # The notice may come before the health reaches 0 or while the hold waits for it.
                self._died = t - self._downed_hint > DEATH_AFTER_S + DOWNED_HINT_S
                fired.append(self._event("player_died" if self._died else "player_down", t))
            if self._dead and health >= self.timing["RESPAWN_HEALTH"]:
                # Not tied to the 'down' hold: health may pass through other values on the way back.
                self._dead = self._died = False
                self._player_holds["down"].reset(False)
                self._armed["health"] = True
                fired.append(self._event("respawned", t))
            if health > 0 and self._crossed_below("health", health, thresholds.health_low):
                fired.append(self._event("health_low", t, percent=round(health * 100)))
        for key, limit, event_id in (("oxygen", thresholds.oxygen_low, "oxygen_low"),
                                     ("hunger", thresholds.hunger_low, "hunger_low"),
                                     ("thirst", thresholds.thirst_low, "thirst_low")):
            if player[f"{key}_max"] > 0 and self._crossed_below(key, player[f"{key}_fraction"], limit):
                fired.append(self._event(event_id, t, percent=round(player[f"{key}_fraction"] * 100)))
        down = health is not None and health <= 0.0
        # No word about the air to a pilot who is down: it changes nothing for them.
        if player["environment_known"] and not down and self._player_holds["breathless"].update(
                not player["breathable"], t):
            fired.append(self._event("not_breathable", t))
        fired += self._exhaustion_events(player["heart_rate"], t)
        if player["intoxication"] > 0 and self._armed.get("sober", True):
            self._armed["sober"] = False
            fired.append(self._event("intoxicated", t))
        elif player["intoxication"] == 0:
            self._armed["sober"] = True
        fired += self._uec_events(player["uec_balance"], t)
        return fired

    def _exhaustion_events(self, rate: float, t: float) -> list[TelemetryEvent]:
        """The heart rate only touches 170+ in spikes of ~0.3 s while sprinting flat out (measured), so
        Count heart rate spikes in a rolling window and rearm after recovery."""
        if rate < self.timing["RECOVERED_BPM"]:
            self._spikes.clear()
            self._armed["exhausted"] = True
            return []
        if rate >= self.timing["EXHAUSTED_BPM"] and (not self._spikes or self._spikes[-1][1] != "high"):
            self._spikes.append((t, "high"))
        elif rate < self.timing["EXHAUSTED_BPM"] and self._spikes and self._spikes[-1][1] == "high":
            self._spikes.append((t, "low"))
        while self._spikes and t - self._spikes[0][0] > self.timing["EXHAUSTED_WINDOW_S"]:
            self._spikes.popleft()
        spikes = sum(1 for _, kind in self._spikes if kind == "high")
        if spikes >= self.timing["EXHAUSTED_SPIKES"] and self._armed.get("exhausted", True):
            self._armed["exhausted"] = False
            return [self._event("exhausted", t)]
        return []

    def _uec_events(self, balance: int, t: float) -> list[TelemetryEvent]:
        if self._uec is None:
            self._uec = balance
            return []
        if balance != self._uec:
            before = self._uec_pending[0] if self._uec_pending else self._uec
            self._uec_pending = (before, t)
            self._uec = balance
            return []
        if self._uec_pending and t - self._uec_pending[1] >= self.timing["UEC_QUIET_S"]:
            before, _ = self._uec_pending
            self._uec_pending = None
            if balance != before:
                return [self._event("uec_changed", t, delta=f"{balance - before:+,}", balance=f"{balance:,}")]
        return []

    # --- vehicle ------------------------------------------------------------------------------------------------

    def _ground_vehicle_events(self, player: dict | None, t: float) -> list[TelemetryEvent]:
        """Ground vehicles send no vehicle frame; only the seat says which vehicle it is
        ('RSI_Ursa_Rover_SCItem_Seat_Pilot_...')."""
        seat = player["seat"] if player and player["locomotion"] == "seated" else ""
        vehicle = ground_vehicle_of(seat) or (seat.split("_SCItem", 1)[0] if "_SCItem" in seat else None)
        if not vehicle:
            self._seat_without_vehicle = None
            self._ground_vehicle = None
            return []
        if self._seat_without_vehicle is None or self._seat_without_vehicle[0] != seat:
            self._seat_without_vehicle = (seat, t)
        since = self._seat_without_vehicle[1]
        if t - since < self.timing["GROUND_VEHICLE_AFTER_S"] or vehicle == self._ground_vehicle:
            return []
        self._ground_vehicle = vehicle
        if since == self._first_frame_t:  # already seated when the stream started: baseline, no event
            return []
        return [self._event("ground_vehicle_entered", t, vehicle=vehicle.replace("_", " "))]

    def _vehicle_events(self, state: dict, t: float, thresholds: Thresholds) -> list[TelemetryEvent]:
        vehicle = state["vehicle"]
        key = vehicle["name"]
        fired = []
        if key != self._vehicle_key:
            if self._last_vehicle_name is not None and key != self._last_vehicle_name:
                fired.append(self._event("vehicle_changed", t, vehicle=vehicle["display_name"]))
            self._vehicle_key = self._last_vehicle_name = key
            self._powered_since = None
            self._baseline(vehicle)
            return fired
        lights, instr = vehicle["lights"], vehicle["instruments"]
        powered, engines_off, shields_down = _ship_readings(vehicle)
        if not powered:
            self._powered_since = None
        elif self._powered_since is None:
            self._powered_since = t
        if engines_off and t - self._powered_since < ENGINES_START_S:
            engines_off = None
        holds = self._holds
        shields = vehicle["shields"]
        if _shields_off(vehicle):
            self._shields_starting = True
        elif shields is None or shields["level"] > 0:
            self._shields_starting = False
        if self._shields_starting:
            shields_down = None
        travel = vehicle["quantum_travel"]
        jumping = travel is not None and travel.get("state") == "QUANTUM_TRAVEL_STATE_TRAVELING"
        cut_short = not jumping and self._jump_eta > JUMP_ABORTED_ETA_S
        self._jump_eta = float(travel.get("eta_seconds", 0.0)) if jumping else 0.0
        # The WPN light at MAJOR with the weapons still powered is some other fault (one gun of six not ready,
        # capture 2026-12-20): "no power" would be false.
        weapons_dead = lights["wpn"] == "major_on" and not (vehicle["power_sent"] and vehicle["power"]["weapons"])
        for key, direct in (("jump", travel), ("shields_down", shields)):
            holds[key].on_s, holds[key].off_s = (0, 0) if direct is not None else self.config["holds"][key]
        off_s = self.config["holds"]["landed"][1]
        settling = self._landed_at is not None and t - self._landed_at < SETTLING_S
        holds["landed"].off_s = max(off_s, UP_AGAIN_S) if settling else off_s
        changes = {
            "powerplant": holds["powerplant"].update(powered, t),
            "engines_off": holds["engines_off"].update(engines_off, t),
            "engines_damaged": holds["engines_damaged"].update(lights["thr"] == "minor_on", t),
            "shields_down": holds["shields_down"].update(shields_down, t),
            # WPN MAJOR only (no power). MINOR also stays on while landed or after quantum mode with the guns firing
            # normally (live test 2026-10-29), so it says too little for an event.
            "weapons_major": holds["weapons_major"].update(weapons_dead, t),
            "boost_critical": holds["boost_critical"].update(instr["boost_critical"], t),
            "landed": holds["landed"].update(vehicle["landed"], t) if vehicle["type"] not in NO_GEAR else None,
            "quantum": holds["quantum"].update(lights["qdrv"] == "nominal", t),
            "jump": holds["jump"].update(
                travel.get("state") == "QUANTUM_TRAVEL_STATE_TRAVELING" if travel is not None else
                lights["thr"] == "major_on" and _weightless(instr["g"]) and not vehicle["landed"], t),
            "prox": holds["prox"].update(_proximity(vehicle), t),
            "hit": holds["hit"].update(lights["hit"] in ("major_flashing", "major_on", "minor_flashing",
                                                         "minor_on"), t),
            "lock": holds["lock"].update(lights["radr"] == "major_on", t),
        }
        if changes["landed"]:
            self._landed_at = t
        on_off = {
            "powerplant": ("powerplant_online", "powerplant_offline"),
            "engines_off": ("engines_offline", None), "engines_damaged": ("engines_damaged", None),
            "shields_down": ("shields_down", "shields_restored"), "weapons_major": ("weapons_unavailable", None),
            "boost_critical": ("boost_depleted", None),
            "landed": ("landed", "took_off"), "quantum": ("quantum_mode_on", "quantum_mode_off"),
            "jump": ("jump_started", "jump_finished"), "prox": ("proximity_warning", None),
            "hit": ("under_fire", None), "lock": ("locked_on", None),
        }
        for name, change in changes.items():
            if change is None:
                continue
            event_id = on_off[name][0 if change else 1]
            if event_id and not (name == "engines_off" and changes["powerplant"] is False):
                destination = (travel or {}).get("destination", {}).get("display_name")
                if event_id == "jump_started" and destination:
                    fired.append(self._event(event_id, t, destination=destination))
                elif event_id == "jump_finished" and cut_short:
                    fired.append(self._event(event_id, t, aborted=True))
                else:
                    fired.append(self._event(event_id, t))
        if shields is not None and _shields_off(vehicle):
            self._shield_ready = False  # coming back up from empty is a recharge, not "low"
        elif shields is not None:
            level = shields["level"]
            if self._shield_ready and 0 < level <= thresholds.shields_low:
                fired.append(self._event("shields_low", t, percent=round(level * 100)))
            if level <= thresholds.shields_low or level >= thresholds.shields_rearm:
                self._shield_ready = level >= thresholds.shields_rearm
        fired += self._deployment_events(vehicle, t)
        hydrogen = instr["hydrogen_fuel"]
        if hydrogen > 0 and self._crossed_below("hydrogen", hydrogen, thresholds.hydrogen_low):
            fired.append(self._event("hydrogen_low", t, percent=round(hydrogen * 100)))
        return fired

    def _baseline(self, vehicle: dict) -> None:
        """A new vehicle: take its current values silently, so entering a ship is not a burst of events."""
        self._holds = self._ship_holds()
        self._shields_starting = False
        lights, instr = vehicle["lights"], vehicle["instruments"]
        powered, engines_off, shields_down = _ship_readings(vehicle)
        self._holds["powerplant"].reset(powered)
        self._holds["engines_off"].reset(engines_off)
        self._holds["engines_damaged"].reset(lights["thr"] == "minor_on")
        shields = vehicle["shields"]
        self._shield_ready = shields is not None and shields["level"] >= self.thresholds.shields_rearm
        self._holds["shields_down"].reset(shields_down)
        self._holds["weapons_major"].reset(
            lights["wpn"] == "major_on" and not (vehicle["power_sent"] and vehicle["power"]["weapons"]))
        self._jump_eta = 0.0
        self._holds["boost_critical"].reset(instr["boost_critical"])
        self._holds["landed"].reset(vehicle["landed"])
        self._landed_at = None
        self._holds["quantum"].reset(lights["qdrv"] == "nominal")
        self._holds["lock"].reset(lights["radr"] == "major_on")
        self._holds["prox"].reset(_proximity(vehicle))
        self._holds["hit"].reset(lights["hit"] in ("major_flashing", "major_on", "minor_flashing", "minor_on"))
        travel = vehicle["quantum_travel"]
        self._holds["jump"].reset(travel.get("state") == "QUANTUM_TRAVEL_STATE_TRAVELING" if travel is not None else lights["thr"] == "major_on" and _weightless(instr["g"]) and not vehicle["landed"])
        self._gear, self._vtol = vehicle["gear"], vehicle["vtol"]
        self._cm = {}
        self._armed.pop("hydrogen", None)  # a new ship's fuel level is its baseline

    def _deployment_events(self, vehicle: dict, t: float) -> list[TelemetryEvent]:
        fired = []
        gear = vehicle["gear"]
        if (gear != self._gear and gear in ("deployed", "retracted") and self._gear is not None
                and vehicle["type"] not in NO_GEAR):
            fired.append(self._event("gear_deployed" if gear == "deployed" else "gear_retracted", t))
        self._gear = gear
        self._vtol = vehicle["vtol"]
        return fired

    # --- countermeasures ------------------------------------------------------------------------------------

    def _countermeasure_events(self, weapons: dict, t: float, thresholds: Thresholds) -> list[TelemetryEvent]:
        fired = []
        for kind, count in weapons["countermeasures"].items():
            known = self._cm.get(kind)
            if known is None:
                self._cm[kind] = {"count": count, "burst": 0}
                continue
            previous = known["count"]
            if count < previous:
                known["burst"] = previous - count
                limit = known["burst"] * thresholds.countermeasure_bursts
                if count == 0:
                    fired.append(self._event("countermeasures_empty", t, kind=kind.capitalize()))
                elif count <= limit < previous:
                    fired.append(self._event("countermeasures_low", t, kind=kind.capitalize(), count=count))
            known["count"] = count
        return fired


def _proximity(vehicle: dict) -> bool:
    """PROX MAJOR (collision danger) while the gear is up."""
    return vehicle["lights"]["prox"] == "major_on" and vehicle["gear"] not in GEAR_DOWN
