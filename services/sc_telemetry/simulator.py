"""The Star Citizen situations Wingman plays without the game: scenarios of beats, the state they describe at any
moment and the telemetry frame the game would send in that state.

scripts/sc_telemetry_fake.py streams them over gRPC like the game; the dev-mode simulator (simulator_control.py)
feeds them into Core directly. Shapes, enums and magnitudes follow the recordings of the live game in
tests/star_citizen/sc_telemetry_fixtures (October and December 2026). Without `live` the frames carry every field
the SDK defines; LIVE_PATHS lists what the live game was seen sending. Since build 5.0.205 (December) that includes
hull, shields, quantum state, spool, calibration, ETA and distance (only while travelling), quantum fuel, the star
system and jurisdiction, the operator and master modes and the manufacturer; not yet seen: the quantum destination
(the HUD shows it, the telemetry does not), a location below the star system, CrimeStat, radiation and
intoxication.

What the December recording of a real round showed, and the scenarios follow: the operator mode is COMBAT in SCM
(not only in a fight) and QUANTUM_NAVIGATION in NAV, where the shield generators and emitters switch off; the vehicle
block arrives some 7.5 s after the pilot sits down and is gone some 7 s before they stand up; gear and VTOL pass
through RETRACTING and DEPLOYING for about 3 s; a ship sits on the pad at a radar altitude of about 3.7 m.

Each beat also carries the Game.log records the game writes in that moment (Beat.log: zones, boarding, injuries, the
weapon drawn, contracts, rewards, ATC), in the live game's shapes, so the cockpit's log view plays without the game.
"""

from __future__ import annotations

import bisect
import math
import time
from dataclasses import dataclass, field

FRAMES_PER_SECOND = 20
FLOAT_MAX = 3.4028234663852886e38
NO_PLANET = 3.4e38
"""The game sends 3.4028235e38 outside a planet's frame; this is the largest value a float field takes here."""
SHIP_GRAVITY = 1.0003417
"""What every recording shows inside a ship or a station, planet or not."""
QUANTUM_SPEED = 6.0e7
"""m/s, about a fifth of the speed of light: a 4.6 Gm jump takes some 77 seconds."""

LIVE_PATHS = frozenset("""
actor.state.location.hierarchy[].display_name actor.state.location.hierarchy[].id
actor.state.location.jurisdiction.display_name actor.state.location.jurisdiction.id actor.state.operator_mode
actor.state.player_name game.game_mode game.state header.game_time_unix_ms header.sequence
vehicle.state.doors.lock_state vehicle.state.doors.open_state vehicle.state.flight.instruments.quantum_fuel
vehicle.state.health vehicle.state.lights_enabled vehicle.state.manufacturer vehicle.state.master_mode.mode
vehicle.state.master_mode.spooled vehicle.state.quantum_travel.spool_ratio vehicle.state.quantum_travel.state
vehicle.state.shields.faces[] vehicle.state.shields.level
vehicle.state.flight.instruments.boost.critical vehicle.state.quantum_travel.calibration_ratio
vehicle.state.quantum_travel.eta_seconds vehicle.state.quantum_travel.remaining_distance_m
actor.environment.breathable_atmosphere actor.environment.external_temperature actor.state.crew_role
actor.state.locomotion actor.state.seat_name actor.state.uec_balance actor.vitals.body_temperature.current
actor.vitals.body_temperature.max actor.vitals.gravity actor.vitals.health.current actor.vitals.health.max
actor.vitals.heart_rate actor.vitals.hunger.current actor.vitals.hunger.max actor.vitals.oxygen.current
actor.vitals.oxygen.max actor.vitals.pressure actor.vitals.thirst.current actor.vitals.thirst.max
events.events[].type
vehicle.state.annunciators.cool vehicle.state.annunciators.hit vehicle.state.annunciators.misl
vehicle.state.annunciators.prox vehicle.state.annunciators.pwr vehicle.state.annunciators.qdrv
vehicle.state.annunciators.radr vehicle.state.annunciators.shld vehicle.state.annunciators.thr
vehicle.state.annunciators.wpn vehicle.state.class_name vehicle.state.flight.instruments.altitude
vehicle.state.flight.instruments.atmospheric_density vehicle.state.flight.instruments.boost.engaged
vehicle.state.flight.instruments.boost.output vehicle.state.flight.instruments.boost.reserves
vehicle.state.flight.instruments.g_meter.current vehicle.state.flight.instruments.g_meter.max
vehicle.state.flight.instruments.heading vehicle.state.flight.instruments.hydrogen_fuel
vehicle.state.flight.instruments.radar_altitude vehicle.state.flight.instruments.speed
vehicle.state.flight.instruments.vertical_speed_indicator vehicle.state.flight.settings.advanced_hud_enabled_nav
vehicle.state.flight.settings.advanced_hud_enabled_scm vehicle.state.flight.settings.advanced_hud_labels
vehicle.state.flight.settings.course_prediction vehicle.state.flight.settings.flight_light_amplification
vehicle.state.flight.settings.ifcs_command_behaviour.active vehicle.state.flight.settings.ifcs_command_behaviour.enabled
vehicle.state.flight.settings.ifcs_core.active vehicle.state.flight.settings.ifcs_core.enabled
vehicle.state.flight.settings.ifcs_coupled.active vehicle.state.flight.settings.ifcs_coupled.enabled
vehicle.state.flight.settings.ifcs_cruise_mode.active vehicle.state.flight.settings.ifcs_cruise_mode.enabled
vehicle.state.flight.settings.ifcs_esp.active vehicle.state.flight.settings.ifcs_esp.enabled
vehicle.state.flight.settings.ifcs_g_safe.active vehicle.state.flight.settings.ifcs_g_safe.enabled
vehicle.state.flight.settings.ifcs_g_safe_disabled_by_boost
vehicle.state.flight.settings.ifcs_gravity_compensation.active
vehicle.state.flight.settings.ifcs_gravity_compensation.enabled
vehicle.state.flight.settings.ifcs_proximity_assist.enabled
vehicle.state.flight.settings.ifcs_proximity_assist_landing.enabled
vehicle.state.flight.settings.ifcs_spacebreak_enables_boost vehicle.state.flight.settings.ifcs_speed_limiter.active
vehicle.state.flight.settings.ifcs_speed_limiter.enabled vehicle.state.flight.settings.ifcs_stability.active
vehicle.state.flight.settings.ifcs_stability.enabled vehicle.state.flight.settings.ifcs_wind_compensation.active
vehicle.state.flight.settings.ifcs_wind_compensation.enabled vehicle.state.flight.state.gear
vehicle.state.flight.state.is_landed vehicle.state.flight.state.vtol vehicle.state.name vehicle.state.power.coolers
vehicle.state.power.engines vehicle.state.power.life_support vehicle.state.power.powerplants
vehicle.state.power.sensors vehicle.state.power.shield_emitters vehicle.state.power.shield_generators
vehicle.state.power.weapons vehicle.state.type weapons.countermeasures[].amount weapons.countermeasures[].type
weapons.settings.gimbals_locked weapons.settings.magnified_ui weapons.settings.precision_lines
weapons.settings.use_fading_pips weapons.weapons[].contained_in_preset weapons.weapons[].is_powered
weapons.weapons[].name weapons.weapons[].ready_to_fire
""".split())
"""Every field path seen in the recordings of the live game (a list's items as `name[]`). --live sends only these."""


# --- ships and places ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Ship:
    class_name: str
    manufacturer: str
    serial: int
    """The game's entity id: the ship is `<class>_<serial>`, its pilot seat and weapons count up from there."""
    weapons: tuple[str, ...]
    decoys: int
    noise: int
    faces: int
    """Shield faces: front and back on small ships, also left and right on bigger ones."""
    seat: str = "SCItem_Seat_Pilot"
    turret: str | None = None
    """The seat name of a manned turret, if the ship has one."""
    kind: str = "SPACESHIP"
    """The game's vehicle type: SPACESHIP, or GRAVLEV for a hover bike."""
    systems: tuple[str, ...] | None = None
    """The power groups it has; None for all of POWER_ORDER."""
    described: bool = True
    """Whether the game sends the vehicle itself; of a rover only the seat and the weapons come (Ursa recording)."""


SHIPS = {
    "cutter": Ship("DRAK_Cutter", "Drake Interplanetary", 907038284543, ("KLWE_LaserRepeater_S2",) * 2, 24, 6, 2),
    "gladius": Ship("AEGS_Gladius", "Aegis Dynamics", 905512770411, ("BEHR_LaserCannon_S3",) * 3, 32, 8, 2),
    "andromeda": Ship("RSI_Constellation_Andromeda", "Roberts Space Industries", 903317245580,
                      ("BEHR_LaserCannon_S5",) * 4 + ("KLWE_LaserRepeater_S3",) * 2, 48, 12, 4,
                      turret="Turret_Top"),
    "caterpillar": Ship("DRAK_Caterpillar", "Drake Interplanetary", 902876113201,
                        ("KLWE_LaserRepeater_S4",) * 2, 30, 8, 4),
    "prospector": Ship("MISC_Prospector", "Musashi Industrial & Starflight Concern", 906114092318, (), 10, 4, 2),
    "vulture": Ship("DRAK_Vulture", "Drake Interplanetary", 904863781525, ("KLWE_LaserRepeater_S1",) * 2, 48, 5, 2),
    # A hover bike: no shields, no life support, no countermeasures (the December session's rider said as much).
    "dragonfly": Ship("DRAK_Dragonfly", "Drake Interplanetary", 908250114377, ("KLWE_LaserRepeater_S1",), 0, 0, 0,
                      kind="GRAVLEV", systems=("powerplants", "coolers", "engines", "sensors", "weapons")),
    "ursa": Ship("RSI_Ursa_Rover", "Roberts Space Industries", 906278872044, ("KLWE_LaserRepeater_S1",) * 2, 0, 0, 0,
                 kind="GROUND", described=False),
}

PLACES = {
    # key: (hierarchy outermost first, jurisdiction, armistice zone)
    "area18": (["Stanton", "ArcCorp", "Area18"], "ArcCorp", True),
    "riker": (["Stanton", "ArcCorp", "Area18", "Riker Memorial Spaceport"], "ArcCorp", True),
    "arccorp": (["Stanton", "ArcCorp"], "ArcCorp", False),
    "stanton": (["Stanton"], "UEE", False),
    "arc_l1": (["Stanton", "ARC-L1 Wide Forest Station"], "ArcCorp", True),
    "arc_l1_space": (["Stanton", "ARC-L1 Wide Forest Station"], "ArcCorp", False),
    "wala": (["Stanton", "ArcCorp", "Wala"], "ArcCorp", False),
    "cru_l1": (["Stanton", "CRU-L1 Ambitious Dream Station"], "Crusader Security", True),
    "cru_l1_space": (["Stanton", "CRU-L1 Ambitious Dream Station"], "Crusader Security", False),
    "outpost": (["Stanton", "ArcCorp", "Wide Forest Outpost"], "ArcCorp", False),
}


LANDING_CODES = {"arc_l1": "RR_ARC_L1", "riker": "ARC_Area18", "cru_l1": "RR_CRU_L1"}
"""The Game.log's location codes (the rules' lookups) of the places a scenario lands at."""


# --- the timeline -------------------------------------------------------------------------------------------

START = dict(
    locomotion="on_foot", ship=None, place="area18", operator="INACTIVE", master="SCM", power=False,
    landed=True, gear="DEPLOYED", planet=True, altitude=320.0, ground=316.3, speed=0.0, heading=84.0, g=1.0,
    gmax=1.0, hydrogen=0.92, quantum_fuel=0.95, boost=1.0, boosting=False, hull=1.0, front=1.0, back=1.0,
    left=1.0, right=1.0, qt="OFF", spool=0.0, calib=0.0, distance=0.0, destination=None, frozen=False,
    hit="NOMINAL", misl="NOMINAL", radr="NOMINAL", prox="NOMINAL", cool="NOMINAL", thr="NOMINAL", firing=False,
    decoys=0.0, noise=0.0, health=100.0, oxygen=1.0, hunger=96.0, thirst=94.0, heart=61.0, body=36.5,
    temp=21.0, breathable=True, pressure=1.0, gravity=SHIP_GRAVITY, radiation=0.0, balance=4_107_874,
    powered=None, linked=True, contract=False, lights=None, coupled=True, seat="pilot", health_max=100.0,
)
"""ground sits 3.7 m under a landed ship, as the radar altitude reads on a pad. linked: whether the game describes the
vehicle the player sits in yet, see Beat and _demo. seat: pilot or turret (the ship's manned turret)."""
POWER_ORDER = ("powerplants", "life_support", "coolers", "engines", "sensors", "shield_generators",
               "shield_emitters", "gravity_generators", "weapons")
"""The systems in the order a pilot brings them up. `powered` names those already on; None means all of them
follow the powerplant."""
CONTINUOUS = frozenset({
    "altitude", "ground", "speed", "heading", "g", "hydrogen", "quantum_fuel", "boost", "hull", "front", "back",
    "left", "right", "spool", "calib", "distance", "decoys", "noise", "health", "oxygen", "hunger", "thirst",
    "heart", "body", "temp", "radiation",
})
"""Values that glide over a beat; every other value changes when the beat starts."""


@dataclass(frozen=True)
class Beat:
    label: str
    length: float = 1.0
    """In --delay units."""
    to: dict = field(default_factory=dict)
    notice: str | None = None
    """The HUD notification the game logs at the same moment."""
    seconds: float | None = None
    """A fixed length that --delay does not change (a quantum jump takes as long as it takes)."""
    linear: bool = False
    snap: bool = False
    """Jump to the new values at once (respawning, boarding)."""
    log: tuple[str, ...] = ()
    """More Game.log records the game writes as the beat starts (hud(), in_hand(), ...), after the notice."""

    @property
    def records(self) -> tuple[str, ...]:
        """The Game.log records of the beat, without their timestamp: the notice first."""
        return ((hud(self.notice),) if self.notice else ()) + self.log


def beat(label: str, length: float = 1.0, *, notice=None, seconds=None, linear=False, snap=False, log=(),
         **to) -> Beat:
    return Beat(label, length, to, notice, seconds, linear, snap, tuple(log))


# --- the Game.log the game writes meanwhile ---------------------------------------------------------------------
# The records in the shapes the live game writes them (a two-hour session of 2026-12-20), so the simulated log runs
# through the same reading rules and state as the game's (simulator_control.SimulatedGameLog).

PLAYER = "MacPilot"
NO_MISSION = "00000000-0000-0000-0000-000000000000"


def hud(text: str, mission: str = NO_MISSION) -> str:
    """A HUD notification as the game logs it."""
    return (f'[Notice] <SHUDEvent_OnNotification> Added notification "{text.rstrip(": ")}: " [7] to queue. '
            f'New queue size: 1, MissionId: [{mission}], ObjectiveId: [] [Team_CoreGameplayFeatures][Missions][Comms]')


def channel(ship: str, owner: str = PLAYER, joined: bool = True) -> str:
    """Boarding a ship or leaving it: the game puts the player into the ship's channel."""
    verb = "You have joined channel" if joined else "You have left the channel"
    return (f'[Notice] <SHUDEvent_OnNotification> Added notification "{verb} \'{ship} : {owner}\'." [7] to queue. '
            f'New queue size: 1, MissionId: [{NO_MISSION}], ObjectiveId: [] [Team_CoreGameplayFeatures][Missions][Comms]')


def attached(item: str, serial: int, port: str) -> str:
    return (f"[Notice] <AttachmentReceived> Player[{PLAYER}] Attachment[{item}_{serial}, {item}, {serial}] "
            f"Status[persistent] Port[{port}] Elapsed[0.8] [Team_CoreGameplayFeatures][Inventory]")


def in_hand(item: str, serial: int) -> str:
    """An item drawn into the player's hand."""
    return attached(item, serial, "weapon_attach_hand_right")


def holster(item: str, serial: int, port: str = "wep_stocked_2") -> str:
    return attached(item, serial, port)


def arrived(location: str) -> str:
    """The game asks for a location's inventory when the player arrives there (a code of the rules' lookups)."""
    return (f"[Notice] <RequestLocationInventory> Player[{PLAYER}] requested inventory for Location[{location}] "
            f"[Team_CoreGameplayFeatures][Inventory]")


def injury(severity: str, part: str, tier: int) -> str:
    return hud(f"{severity} Injury Detected - {part} - Tier {tier} Treatment Required ")


def contract_lines(mission: str, name: str, *objectives: str) -> tuple[str, ...]:
    return (hud(f"Contract Accepted: {name}", mission),
            *(hud(f"New Objective: {objective}", mission) for objective in objectives))


ROUTE_SET = ("[Notice] <Player Selected Quantum Target - Local> [ItemNavigation][CL][1] | NOT AUTH | "
             "{ship}[1]|CSCItemNavigation::OnPlayerSelectedQuantumTarget|Player has selected point 1 as their "
             "destination, routing locally [Team_CGP4][QuantumTravel]")
ARMISTICE_IN = hud("Entering Armistice Zone - Combat Prohibited")
ARMISTICE_OUT = hud("Leaving Armistice Zone - Caution Advised")
HANGAR_READY = hud("Hangar Request Completed")
RIFLE = ("behr_rifle_ballistic_01", 909156700101)
"""A P4-AR, the rifle the on-foot fights draw."""
PISTOL = ("klwe_pistol_energy_01", 909156700102)
MULTITOOL = ("grin_multitool_01", 909156700103)
DELIVERY = "5d0c6c1e-3f0a-4c55-9a43-4b8f0d1e2a01"
"""The mission id of the tracked delivery (CONTRACT)."""
BOUNTY = "9b7e2f44-1c3d-4e8a-b0f5-77a1c2d3e4f5"


def board(key: str, **more) -> dict:
    """Sitting down in a ship: its countermeasures and full shields, inside air and gravity, power off."""
    ship = SHIPS[key]
    return {**dict(locomotion="seated", ship=key, seat="pilot", power=False, operator="INACTIVE", qt="OFF",
                   decoys=float(ship.decoys), noise=float(ship.noise), hull=1.0, front=1.0, back=1.0, left=1.0,
                   right=1.0, temp=21.0, breathable=True, pressure=1.0, gravity=SHIP_GRAVITY, gmax=1.0, boost=1.0),
            **more}


POWER_ON = dict(power=True, operator="FLIGHT", qt="IDLE")
LEAVE_SHIP = dict(locomotion="on_foot", ship=None, seat="pilot", power=False, operator="INACTIVE", speed=0.0)


class Timeline:
    """The beats of a scenario laid out in time; `at(t)` is the game's state at t seconds."""

    def __init__(self, beats: list[Beat], delay: float, start: dict | None = None) -> None:
        state = {**START, **(start or {})}
        self.spans = []  # (start time, duration, beat, values before, values after)
        t = 0.0
        for item in beats:
            duration = item.seconds if item.seconds is not None else item.length * delay
            after = {**state, **item.to}
            after["gmax"] = max(after["gmax"], after["g"]) if "gmax" not in item.to else after["gmax"]
            self.spans.append((t, duration, item, state, after))
            state, t = after, t + duration
        self.starts = [span[0] for span in self.spans]
        self.duration = t

    def at(self, t: float) -> dict:
        t = min(max(t, 0.0), self.duration - 1e-9)
        start, duration, item, before, after = self.spans[bisect.bisect_right(self.starts, t) - 1]
        p = (t - start) / duration if duration else 1.0
        ease, slope = (p, 1.0) if item.linear else (p * p * (3 - 2 * p), 6 * p * (1 - p))
        state = dict(after)
        if not item.snap:
            for key in CONTINUOUS:
                a, b = before[key], after[key]
                if a != b:
                    state[key] = a + (b - a) * ease
        climb = after["altitude"] - before["altitude"]
        state["vsi"] = climb / duration * slope if duration and not item.snap and before["planet"] else 0.0
        state["beat"] = item
        return state

    def beat_starts(self) -> list[tuple[float, Beat]]:
        return [(span[0], span[2]) for span in self.spans]


# --- the scenarios ------------------------------------------------------------------------------------------

def _on_foot() -> list[Beat]:
    return [
        beat("Walking through Area18", log=(arrived("ARC_Area18"), ARMISTICE_IN)),
        beat("Browsing the shops on the plaza", hunger=95.0, thirst=92.0, heart=68.0,
             log=(in_hand("Drink_bottle_cruz_01_dark_a", 909156700102),)),
        beat("Running for the spaceport tram", heart=124.0),
        beat("Sprinting the last stretch", heart=163.0, hunger=94.0, thirst=89.0),
        beat("Catching breath in the spaceport", 1.5, heart=66.0, place="riker", log=(HANGAR_READY,)),
    ]


def _eva(inside: bool = False) -> list[Beat]:
    """`inside`: the player is in the station's armistice zone already (the log says so only on entering)."""
    return [
        beat("In the airlock of ARC-L1", place="arc_l1", log=() if inside else (arrived("RR_ARC_L1"), ARMISTICE_IN)),
        beat("Outer door open: EVA", locomotion="eva", gravity=0.0, pressure=0.0012, temp=-0.3, breathable=False,
             place="arc_l1_space", heart=72.0, log=(ARMISTICE_OUT,)),
        beat("Drifting along the hull", 1.5, oxygen=0.82, temp=-0.6, heart=78.0, log=(in_hand(*MULTITOOL),)),
        beat("Back to the airlock", oxygen=0.74, heart=84.0, log=(holster(*MULTITOOL, port="utility_attach_1"),)),
        beat("Inside again", snap=True, locomotion="on_foot", gravity=SHIP_GRAVITY, pressure=1.0, temp=21.0, breathable=True,
             place="arc_l1", oxygen=1.0, heart=66.0, log=(ARMISTICE_IN,)),
    ]


def _take_off(to_orbit: bool) -> list[Beat]:
    beats = [
        beat("Powerplant on", **POWER_ON),
        # Hovering over the pad with the gear down long enough for the cockpit's "gear still down" warning.
        beat("Lifting off the pad, gear still down", 1.6, landed=False, altitude=338.0, speed=6.0, g=1.1, heart=66.0),
        beat("Gear up, climbing out", gear="RETRACTED", altitude=1500.0, speed=120.0, heading=118.0, g=1.3,
             place="arccorp", log=(ARMISTICE_OUT,)),
    ]
    if to_orbit:
        return beats + [
            beat("Climbing through the clouds", 1.5, altitude=9000.0, speed=215.0, heading=131.0, g=1.4,
                 hydrogen=0.88),
            beat("Leaving the atmosphere", 1.5, altitude=60000.0, speed=880.0, hydrogen=0.83, g=0.6),
            beat("In orbit above ArcCorp", planet=False, speed=1020.0, g=0.2, heading=140.0,
                 log=(hud("Entered Monitored Space"),)),
        ]
    return beats + [
        beat("Cruising over the city", 1.5, altitude=2600.0, speed=210.0, heading=152.0, g=1.0, hydrogen=0.89),
        beat("Banking towards the spaceport", altitude=2100.0, speed=180.0, heading=268.0, g=2.4),
        beat("Approach", altitude=900.0, speed=90.0, heading=274.0, g=1.1, hydrogen=0.87, place="riker",
             log=(ARMISTICE_IN, HANGAR_READY)),
        beat("Gear down", gear="DEPLOYED", altitude=420.0, speed=25.0, g=1.0),
        beat("Touchdown", landed=True, altitude=320.0, speed=0.0, log=(arrived("ARC_Area18"),)),
        beat("Powerplant off", power=False, operator="INACTIVE", qt="OFF"),
    ]


def _transit(destination: str, arrive: str, distance: float, fuel: tuple[float, float],
             ship: str = "DRAK_Cutter") -> list[Beat]:
    """A jump as a real one went (December recording): NAV spools the drive in about 5 s and a destination
    calibrates in about 7.5 s, both while the drive reports IDLE (the game never sent ALIGNING); TRAVELING carries
    the distance and ETA; after it COOLDOWN for some 3 s while the spool drops and fills again."""
    return [
        beat("NAV mode, quantum drive spooling", seconds=5, linear=True, operator="QUANTUM_NAVIGATION",
             master="NAVIGATION", qt="IDLE", spool=1.0, quantum_fuel=fuel[0]),
        beat("Destination selected, calibrating", seconds=7.5, linear=True, destination=destination,
             distance=distance, calib=1.0, speed=240.0,
             log=(ROUTE_SET.format(ship=ship), hud(f"Quantum Travel Calibration Started By {PLAYER}"))),
        beat(f"Quantum travel to {destination}", seconds=distance / QUANTUM_SPEED, linear=True, qt="TRAVELING",
             distance=0.0, quantum_fuel=fuel[1], thr="MAJOR_ON", g=0.0, frozen=True, place="stanton"),
        beat("Dropping out of quantum, drive cooling down", seconds=3, qt="COOLDOWN", spool=0.2, calib=0.0,
             thr="NOMINAL", g=0.4, frozen=False, speed=150.0, place=arrive,
             log=(hud(f"Entered {PLACES[arrive][1]} Jurisdiction"),)),
        beat("Drive ready again", seconds=3, qt="IDLE", spool=1.0, destination=None, speed=90.0),
        beat("Back to SCM", operator="FLIGHT", master="SCM", spool=0.0, speed=70.0, g=0.2),
    ]


def _combat(faces: int, decoys: float, noise: float) -> list[Beat]:
    """A bounty on a hostile scout: accepted on patrol, its objective done when the target goes down."""
    sides = ("front", "back", "left", "right")[:faces]
    def shields(*values):
        return dict(zip(("front", "back", "left", "right"), values))
    return [
        beat("Combat mode, patrolling", operator="COMBAT", master="SCM", speed=185.0, heading=210.0, g=1.2,
             log=contract_lines(BOUNTY, "Bounty: Hostile Scout", "Destroy the hostile scout")),
        beat("Locked on by a hostile", radr="MAJOR_ON", heart=79.0, speed=205.0, heading=236.0),
        beat("Missile inbound, decoys out, boost", misl="MAJOR_FLASHING", decoys=decoys - 8, boosting=True,
             boost=0.42, speed=310.0, g=6.4, heart=94.0, heading=302.0),
        beat("Missile evaded", 0.6, misl="NOMINAL", boosting=False, g=2.1, speed=230.0),
        beat("Taking hits on the front shield", hit="MAJOR_FLASHING", firing=True, prox="MINOR_ON",
             hull=0.96, heart=106.0, boost=0.6, **shields(0.38, 0.82, 0.7, 0.76)),
        beat("Shields collapsing", 0.6, hull=0.93, heart=112.0, **{side: 0.0 for side in sides}),
        beat("Shields down, hull hit", thr="MINOR_ON", hull=0.81, heart=118.0, noise=noise - 2),
        beat("Returning fire, shields regenerating", 1.5, hit="NOMINAL", prox="NOMINAL", boost=0.85, g=3.2,
             **shields(0.52, 0.41, 0.47, 0.5)),
        beat("Target destroyed", radr="NOMINAL", firing=False, thr="NOMINAL", heart=78.0, speed=120.0, g=1.0,
             **shields(0.93, 0.9, 0.92, 0.94),
             log=(hud("Objective Complete: Destroy the hostile scout", BOUNTY),
                  hud("Contract Complete: Bounty: Hostile Scout", BOUNTY))),
    ]


def _land(place: str) -> list[Beat]:
    return [
        beat("Landing clearance", operator="FLIGHT", master="SCM", place=place, speed=45.0, heading=12.0,
             log=(ARMISTICE_IN, HANGAR_READY)),
        beat("Gear down", gear="DEPLOYED", speed=8.0),
        beat("On the pad", landed=True, speed=0.0, g=1.0, log=(arrived(LANDING_CODES[place]),)),
    ]


def _demo() -> tuple[dict, list[Beat]]:
    """A pilot's ordinary round, in real time and in a loop, timed after two real ones (December recordings, one
    with video): walk to the hangar, sit down, wait for the ship to show up in the telemetry, power it up from
    cold, take off, fly a lap over Area18 with a short switch to NAV, land, power down, wait for the seat to be
    released and walk back. It ends where it
    starts, so --loop runs on without a jump; every step lasts long enough to read the instruments."""
    but_engines = frozenset(POWER_ORDER) - {"engines"}
    lobby = dict(place="riker", heart=62.0, hydrogen=0.92, contract=True)
    return lobby, [
        beat("In the lobby of Riker Memorial Spaceport", seconds=8,
             log=(arrived("ARC_Area18"), ARMISTICE_IN,
                  *contract_lines(DELIVERY, CONTRACT["details"]["title"],
                                  CONTRACT["details"]["current_objective"]["text"]))),
        beat("Walking to the hangar", seconds=16, heart=76.0, log=(HANGAR_READY,)),
        beat("Jogging the last bit", seconds=8, heart=98.0),
        beat("Climbing aboard the Drake Cutter", seconds=6, heart=86.0),
        beat("Walking to the cockpit", seconds=6, heart=78.0),
        # Seated, but the game describes the ship only some 7.5 s later, still cold.
        beat("Sitting down, the ship not in the telemetry yet", seconds=7.5, snap=True,
             **board("cutter", place="riker", heart=74.0, linked=False, front=0.0, back=0.0),
             log=(channel("Drake Cutter"),)),
        beat("Ship in the telemetry, powered down", seconds=3, linked=True),
        # A cold start as recorded: the systems within a second, the engines 1.6 s later, the shields charging for
        # some 8 s with their light on (the game says "Shields down").
        beat("Power on, systems up", seconds=1.6, power=True, powered=but_engines, operator="FLIGHT", qt="IDLE"),
        beat("Engines on, shields charging", seconds=8, powered=None, front=1.0, back=1.0, heart=70.0),
        beat("Lifting off the pad", seconds=8, landed=False, altitude=338.0, speed=6.0, g=1.1),
        beat("Gear retracting", seconds=3.3, gear="RETRACTING", altitude=420.0, speed=30.0, g=1.2),
        beat("Gear up, climbing out", seconds=10, gear="RETRACTED", altitude=1200.0, speed=120.0, heading=118.0,
             g=1.3, place="area18"),
        beat("Cruising over Area18", seconds=16, altitude=2600.0, speed=210.0, heading=190.0, g=1.0,
             hydrogen=0.905),
        # NAV for a moment: the game reports quantum navigation, the drive spools, the shields switch off.
        beat("NAV mode, quantum drive spooling, shields off", seconds=8, master="NAVIGATION", spool=1.0,
             front=0.6, back=0.6, speed=215.0, heading=230.0),
        beat("Back to SCM, shields recharging", seconds=8, master="SCM", spool=0.0, front=1.0, back=1.0,
             heading=290.0, altitude=2400.0, speed=185.0, g=2.3, heart=74.0),
        beat("Coming about", seconds=14, altitude=2200.0, speed=195.0, heading=395.0, g=1.8, hydrogen=0.895),
        beat("Heading back to the spaceport", seconds=12, altitude=1600.0, speed=150.0, heading=444.0, g=1.0,
             place="riker"),
        beat("Approach", seconds=12, altitude=900.0, speed=80.0, g=1.1, prox="MINOR_ON", log=(HANGAR_READY,)),
        beat("Gear deploying", seconds=3.3, gear="DEPLOYING", altitude=600.0, speed=40.0),
        beat("Gear down, close to the pad", seconds=6, gear="DEPLOYED", altitude=330.0, speed=10.0, g=1.0,
             prox="MAJOR_ON"),
        beat("Touchdown", seconds=4.4, landed=True, altitude=320.0, speed=0.0, heading=444.0, prox="NOMINAL"),
        beat("Engines off", seconds=4, powered=but_engines, hydrogen=0.92),
        beat("Power off", seconds=2, power=False, powered=None),
        # The game lets go of the ship some 6 s before the pilot stands up.
        beat("Ship gone from the telemetry, still seated", seconds=6, linked=False),
        beat("Standing up", seconds=4, snap=True, **LEAVE_SHIP, heart=72.0,
             log=(channel("Drake Cutter", joined=False),)),
        beat("Walking out of the ship", seconds=8, heart=74.0),
        beat("Back to the lobby", seconds=10, heart=62.0),
    ]


def _power_restart() -> list[Beat]:
    """Systems switched off and on one at a time in flight, with the timing of the December recording (t 217-240):
    each comes back within one to four seconds, its light going off and on with it."""
    every = frozenset(POWER_ORDER)
    def without(*names: str) -> frozenset:
        return every - set(names)
    return [
        beat("Weapons off", seconds=2.6, powered=without("weapons")),
        beat("Weapons on", seconds=2.7, powered=None),
        beat("Shields off", seconds=2.7, powered=without("shield_generators", "shield_emitters")),
        beat("Shields on", seconds=2.6, powered=None),
        beat("Engines off", seconds=4.1, powered=without("engines")),
        beat("Engines on", seconds=2.5, powered=None),
        beat("Sensors off", seconds=1.3, powered=without("sensors")),
        beat("Sensors on", seconds=1.9, powered=None),
        beat("Life support off", seconds=1.2, powered=without("life_support")),
        beat("Life support on", seconds=4, powered=None),
    ]


def _turret() -> tuple[dict, list[Beat]]:
    """A crew member in the top turret of a Constellation someone else flies, as the December session's gunner sat
    in a Liberator's: the turret seat and the gunner role come at once, the ship some 7 s later. The turret itself
    sends no aim or heat; what moves is the ship around it, its shields and its lights."""
    ship = SHIPS["andromeda"]
    flying = dict(planet=False, landed=False, gear="RETRACTED", g=0.4, place="arc_l1_space", speed=150.0,
                  **POWER_ON)
    return {**board("andromeda"), **flying}, [
        beat("Climbing into the top turret", seconds=7, snap=True, seat="turret", linked=False, heart=72.0,
             log=(channel("RSI Constellation Andromeda", owner="CaptainVega"),)),
        beat("In the turret, the ship in the telemetry", seconds=6, linked=True, heart=66.0),
        beat("Scanning for targets", 1.5, speed=185.0, heading=210.0, g=0.8),
        beat("Locked on by a hostile", radr="MAJOR_ON", heart=82.0, speed=230.0, heading=244.0, g=2.6),
        beat("Firing on the hostile", firing=True, heart=96.0, g=3.4, speed=260.0),
        beat("Taking hits on the shields", hit="MAJOR_FLASHING", heart=108.0, hull=0.95,
             **dict(zip(("front", "back", "left", "right"), (0.41, 0.77, 0.62, 0.7)))),
        beat("Target destroyed", 1.5, hit="NOMINAL", radr="NOMINAL", firing=False, heart=80.0, speed=170.0, g=0.9,
             **dict(zip(("front", "back", "left", "right"), (0.84, 0.9, 0.88, 0.9)))),
        beat("Leaving the turret", seconds=6, linked=False, heart=70.0),
        beat("Standing up", seconds=4, snap=True, **LEAVE_SHIP, place="arc_l1", heart=68.0,
             log=(channel("RSI Constellation Andromeda", owner="CaptainVega", joined=False), ARMISTICE_IN)),
    ]


def _hover_bike() -> tuple[dict, list[Beat]]:
    """A ride on a Drake Dragonfly out of Area18, after the five rides of the December session: the bike floats
    some 1.4 m over the ground parked and 8 m riding, its gear lowering and rising by itself, at up to about
    190 m/s; outside the air is warm and breathable."""
    bike = dict(temp=28.0, pressure=1.02, breathable=True, gravity=SHIP_GRAVITY, planet=True, landed=True,
                gear="DEPLOYED", altitude=321.4, ground=320.0, place="area18", heart=66.0)
    return {**board("dragonfly"), **bike}, [
        beat("Sitting down on the Dragonfly, not in the telemetry yet", seconds=3, linked=False,
             log=(channel("Drake Dragonfly"),)),
        beat("Bike in the telemetry, powered down", seconds=4, linked=True),
        beat("Power on", seconds=4, **POWER_ON),
        beat("Lifting off the ground", seconds=3.3, landed=False, gear="RETRACTING", altitude=326.0, speed=4.0),
        beat("Riding out of the city", gear="RETRACTED", altitude=328.0, speed=85.0, heading=96.0, g=1.1,
             place="arccorp", heart=74.0, log=(ARMISTICE_OUT,)),
        beat("Full throttle across the dunes", 1.5, boosting=True, boost=0.4, altitude=352.0, ground=344.0,
             speed=188.0, heading=121.0, g=1.4, heart=88.0),
        beat("Weaving through the rocks", boosting=False, boost=0.8, altitude=341.0, ground=333.0, speed=96.0,
             heading=74.0, g=2.2),
        beat("Slowing down at the outpost", altitude=336.0, ground=329.0, speed=22.0, heading=88.0, g=1.0,
             place="outpost"),
        beat("Setting down", seconds=3.3, gear="DEPLOYING", altitude=330.4, speed=0.0),
        beat("Parked", seconds=4, gear="DEPLOYED", landed=True, boost=1.0),
        beat("Power off", seconds=3, power=False, operator="INACTIVE", qt="OFF"),
        beat("Standing up", seconds=4, snap=True, **LEAVE_SHIP, heart=70.0,
             log=(channel("Drake Dragonfly", joined=False), in_hand(*RIFLE))),
    ]


def _rover() -> tuple[dict, list[Beat]]:
    """A drive in an Ursa Rover, after the October recording: the game describes no vehicle, so there is no speed, no
    fuel and no hull, only the seat, the weapons and the player."""
    rover = dict(temp=21.0, pressure=1.0, breathable=True, planet=True, place="outpost", heart=60.0, linked=True)
    return {**board("ursa"), **rover}, [
        beat("Sitting in the Ursa Rover", seconds=8),
        beat("Driving away from the outpost", place="arccorp", heart=68.0),
        beat("Bouncing over the rocks", heart=84.0),
        beat("Back at the outpost", place="outpost", heart=66.0),
        beat("Standing up", seconds=4, snap=True, **LEAVE_SHIP, heart=64.0),
    ]


def _on_foot_combat() -> tuple[dict, list[Beat]]:
    """A fight at an outpost on foot. The telemetry has no on-foot weapon: health falling is what the game shows of
    it, in steps of hits, and a med pen bringing it back."""
    outside = dict(place="outpost", temp=28.0, pressure=1.02, breathable=True, heart=74.0)
    return outside, [
        beat("Walking up to the outpost", heart=82.0, log=(in_hand(*RIFLE),)),
        beat("Taking fire from the gate", 0.6, health=78.0, heart=112.0, log=(injury("Minor", "Torso", 3),)),
        beat("Behind cover, returning fire", heart=128.0),
        beat("Hit again on the way in", 0.6, health=54.0, heart=146.0,
             log=(injury("Severe", "Left arm", 1), hud("Bleeding"))),
        # The med pen brings health back, not the injuries: those wait for a med bed.
        beat("Med pen", health=86.0, heart=132.0, log=(holster(*RIFLE),)),
        beat("Clearing the last hostile", health=71.0, heart=124.0, log=(in_hand(*PISTOL),)),
        beat("Area clear", 2.0, heart=84.0, log=(holster(*PISTOL, port="wep_sidearm"),)),
    ]


def _tour() -> tuple[dict, list[Beat]]:
    """Every moment Core raises an event for, in one story, for the tests and the command line: on foot, a flight
    to orbit, a jump, a fight, a bounty, low fuel, a landing, an EVA that ends badly and the respawn. Not offered in
    the controller: parts of it are not recorded yet."""
    cutter = SHIPS["cutter"]
    return {}, [
        *_on_foot(),
        beat("Boarding the Drake Cutter", snap=True, **board("cutter"), log=(channel("Drake Cutter"),)),
        *_take_off(to_orbit=True),
        *_transit("ARC-L1 Wide Forest Station", "arc_l1_space", 4.6e9, (0.95, 0.87)),
        *_combat(cutter.faces, cutter.decoys, cutter.noise),
        beat("Bounty paid", balance=4_120_374, notice="Awarded 12500 aUEC:"),
        beat("Hydrogen low", hydrogen=0.1, notice="Low Fuel"),
        *_land("arc_l1"),
        beat("Leaving the ship", snap=True, **LEAVE_SHIP, log=(channel("Drake Cutter", joined=False),)),
        *_eva(inside=True)[:3],
        beat("Suit breach", health=0.0, oxygen=0.12, heart=150.0,
             log=(injury("Moderate", "Torso", 2), injury("Minor", "Head", 3), hud("Bleeding"))),
        beat("Incapacitated", 0.5, notice="Incapacitated", log=(hud("Emergency Services Are En Route"),)),
        beat("Respawned in the ARC-L1 med bay", snap=True, health=100.0, oxygen=1.0, heart=64.0, gravity=SHIP_GRAVITY,
             pressure=1.0, temp=21.0, breathable=True, locomotion="on_foot", place="arc_l1", hunger=88.0,
             thirst=82.0, log=(ARMISTICE_IN,)),
        beat("Walking to the hangar", heart=70.0, log=(HANGAR_READY,)),
    ]


def _single(scenario: str) -> tuple[dict, list[Beat]]:
    """(the state it starts in, its beats). Every scenario opens with a quiet beat: the baseline."""
    space = dict(planet=False, landed=False, gear="RETRACTED", g=0.2, **POWER_ON)
    if scenario == "demo":
        return _demo()
    if scenario == "power-restart":
        return ({**board("cutter"), **dict(planet=False, landed=False, gear="RETRACTED", g=0.2, **POWER_ON),
                 "place": "arc_l1_space", "speed": 120.0},
                [beat("Cutter in flight, all systems on", seconds=4, log=(channel("Drake Cutter"),)),
                 *_power_restart()])
    if scenario == "on-foot":
        return {}, _on_foot()
    if scenario == "on-foot-combat":
        return _on_foot_combat()
    if scenario == "turret":
        return _turret()
    if scenario == "hover-bike":
        return _hover_bike()
    if scenario == "rover":
        return _rover()
    if scenario == "eva":
        return {"place": "arc_l1"}, _eva()
    if scenario == "flight":
        return {**board("cutter"), "place": "riker"}, [
            beat("In the Drake Cutter on the pad", log=(channel("Drake Cutter"), ARMISTICE_IN)), *_take_off(False)]
    if scenario == "combat":
        ship = SHIPS["gladius"]
        return ({**board("gladius"), **space, "place": "arc_l1_space", "speed": 160.0},
                [beat("Gladius on patrol near ARC-L1", log=(channel("Aegis Gladius"),)),
                 *_combat(ship.faces, ship.decoys, ship.noise),
                 beat("Bounty paid", balance=4_119_874, notice="Awarded 12000 aUEC")])
    if scenario == "transit":
        return ({**board("andromeda"), **space, "place": "arccorp", "speed": 900.0, "contract": True},
                [beat("Constellation Andromeda in ArcCorp orbit",
                      log=(channel("RSI Constellation Andromeda"),
                           *contract_lines(DELIVERY, CONTRACT["details"]["title"],
                                           CONTRACT["details"]["current_objective"]["text"]))),
                 *_transit("ARC-L1 Wide Forest Station", "arc_l1_space", 4.6e9, (0.95, 0.88),
                           ship="RSI_Constellation_Andromeda"),
                 *_land("arc_l1"),
                 beat("Cargo delivered", balance=4_126_374,
                      log=(hud(f"Objective Complete: {CONTRACT['details']['current_objective']['text']}", DELIVERY),
                           hud(f"Contract Complete: {CONTRACT['details']['title']}", DELIVERY),
                           hud("Awarded 18500 aUEC")))])
    raise ValueError(scenario)


SCENARIOS = ("tour", "demo", "on-foot", "on-foot-combat", "power-restart", "eva", "flight", "combat", "transit",
             "turret", "hover-bike", "rover")


# The test states of the live view, by the mode and the situations each brings on screen (services/sc_telemetry/
# situation.py), with what Wingman was handed to build them after: recordings of the live game
# (tests/star_citizen/sc_telemetry_fixtures) and whether a video of that session came with them, so what the game
# showed at each moment is known. Only a state with both is offered in the simulator's controller; the others are
# the list of what to record next. A situation of None is the mode's own panel. Every built scenario is offered in the
# controller, so each mode and situation has live values to build a cockpit with; turret and hover bike follow the
# ranges of an annotated December session that is not among the fixtures.
CATALOG: tuple[dict, ...] = (
    {"id": "on-foot", "mode": "on_foot", "situations": (None,), "video": True,
     "recordings": ("terrapin_quantum_2026-12-19", "terrapin_round_2026-12-19", "sprint_2026-10-27")},
    {"id": "eva", "mode": "on_foot", "situations": (None,), "video": False,
     "recordings": ("terrapin_round_2026-12-19", "eva_door_2026-10-27")},
    {"id": "on-foot-combat", "mode": "on_foot", "situations": (None, "combat"), "video": False,
     "recordings": ("grenade_respawn_2026-10-28",)},
    {"id": "demo", "mode": "ship", "situations": (None, "landing", "quantum"), "video": True,
     "recordings": ("terrapin_quantum_2026-12-19", "terrapin_round_2026-12-19")},
    {"id": "transit", "mode": "ship", "situations": ("quantum",), "video": True,
     "recordings": ("terrapin_quantum_2026-12-19", "vulture_jump_2026-10-27")},
    {"id": "power-restart", "mode": "ship", "situations": (None,), "video": True,
     "recordings": ("terrapin_quantum_2026-12-19", "power_restart_2026-10-27")},
    {"id": "flight", "mode": "ship", "situations": ("landing",), "video": False,
     "recordings": ("planet_arrival_2026-10-26", "planet_yaw_2026-10-26", "countermeasures_2026-10-28")},
    {"id": "combat", "mode": "ship", "situations": ("combat",), "video": False,
     "recordings": ("combat_2026-10-28", "countermeasures_2026-10-28")},
    {"id": "turret", "mode": "turret", "situations": (None,), "video": False, "recordings": ()},
    {"id": "hover-bike", "mode": "ground_vehicle", "situations": (None,), "video": False, "recordings": ()},
    {"id": "rover", "mode": "ground_vehicle", "situations": (None,), "video": False,
     "recordings": ("ursa_2026-10-28",)},
)


def timeline(scenario: str = "tour", delay: float = 10.0) -> Timeline:
    start, beats = _tour() if scenario == "tour" else _single(scenario)
    return Timeline(beats, delay, start)


# --- frames ------------------------------------------------------------------------------------------------

CONTRACT = {
    "revision": 1,
    "details": {
        "contract_id": "fake-delivery-1", "title": "Medical supplies for ARC-L1", "giver_name": "Covalex Shipping",
        "current_objective": {"text": "Deliver 4 SCU of medical supplies to ARC-L1 Wide Forest Station"},
        "objectives_completed": 1, "objectives_total": 3,
        # Filled in per frame (contract()), so the time left counts down however long Core runs.
        "ends_at_unix_ms": 0,
    },
}
"""A tracked contract as the SDK defines it (not recorded from the live game yet), for the demo and the jump."""


def contract() -> dict:
    """The tracked contract with 45 minutes left on a clock that starts over each hour, so it never runs out
    while Core runs and still counts down from one frame to the next."""
    left = 45 * 60 - (time.time() % 3600) * 0.75
    details = {**CONTRACT["details"], "ends_at_unix_ms": int((time.time() + left) * 1000)}
    return {**CONTRACT, "details": details}


def operator_mode(s: dict) -> str:
    """What the game reports for a seated pilot: COMBAT in SCM and QUANTUM_NAVIGATION in NAV, from the moment they
    sit down, cold ship or not, until they stand up (December recordings); mining, salvage, scanning and the rest
    keep their own mode."""
    if s["operator"] in ("INACTIVE", "FLIGHT", "COMBAT", "QUANTUM_NAVIGATION"):
        return "QUANTUM_NAVIGATION" if s["master"] == "NAVIGATION" else "COMBAT"
    return s["operator"]


UNIVERSE_START_MS = 31_132_512_000_000
"""Midnight before 2956-07-20, in the simulator's universe."""


def render(state: dict, t: float | None = None, live: bool = False) -> dict:
    """The frame the game sends in this state. `t` (seconds of play) lets values drift as they do in the game;
    None keeps them still."""
    def wobble(period: float, size: float) -> float:
        return size * math.sin(t / period) if t is not None else 0.0

    s = state
    seated = s["locomotion"] == "seated" and s["ship"]
    hierarchy, jurisdiction, armistice = PLACES[s["place"]]
    actor = {
        "state": {
            "locomotion": f"ACTOR_LOCOMOTION_STATE_{s['locomotion'].upper()}",
            "uec_balance": str(s["balance"]),
            "operator_mode": f"ACTOR_OPERATOR_MODE_{operator_mode(s) if seated else 'INACTIVE'}",
            "player_name": PLAYER,
            "crime_stat": 0,
            **({"tracked_contract": contract()} if s["contract"] else {}),
            "location": {
                "hierarchy": [{"id": name.lower().replace(" ", "_"), "display_name": name} for name in hierarchy],
                "jurisdiction": {"id": jurisdiction.lower().replace(" ", "_"), "display_name": jurisdiction},
                "armistice_zone": armistice,
            },
        },
        "vitals": {
            "health": {"current": s["health"], "max": s["health_max"]},
            "oxygen": {"current": s["oxygen"], "max": 1.0},
            "hunger": {"current": s["hunger"], "max": 100.0},
            "thirst": {"current": s["thirst"], "max": 100.0},
            "body_temperature": {"current": s["body"] + wobble(23.0, 0.03), "max": 100.0},
            "heart_rate": s["heart"] + wobble(2.3, 1.4),
            "gravity": s["gravity"],
            "pressure": s["pressure"],
            "intoxication_level": 0,
        },
        "environment": {"external_temperature": s["temp"] + wobble(17.0, 0.05),
                        "breathable_atmosphere": s["breathable"], "ambient_radiation_rate": s["radiation"]},
    }
    frame = {"actor": actor, "game": {"state": "GAME_STATE_IN_GAME", "debug": _debug(t, wobble)}}
    if seated:
        ship = SHIPS[s["ship"]]
        turret = s["seat"] == "turret" and ship.turret
        actor["state"]["seat_name"] = f"{ship.class_name}_{ship.turret if turret else ship.seat}_{ship.serial + 33}"
        if turret:
            # The gunner role comes with the seat, before the ship is described (December recording).
            actor["state"]["crew_role"] = "ACTOR_CREW_ROLE_GUNNER"
        if s["linked"]:
            actor["state"].setdefault("crew_role", "ACTOR_CREW_ROLE_PILOT")
            if ship.described:
                frame["vehicle"] = {"state": _vehicle(s, ship, wobble)}
            frame["weapons"] = _weapons(s, ship, t)
    return _live_only(frame) if live else frame


def _debug(t: float | None, wobble) -> dict:
    """The game's debug statistics, as with its option Game Telemetry Debug Info on: a steady computer, and a
    server that stumbles for a few seconds every minute, so a trend has something to show."""
    fps = 72.0 + wobble(7.0, 9.0) + wobble(1.3, 2.5)
    stumble = t is not None and 40.0 <= t % 60.0 < 46.0
    server_fps = (9.0 if stumble else 29.0) + wobble(3.1, 1.2)
    return {
        "fps": fps,
        "frame_time_ms": 1000.0 / fps,
        "main_thread_ms": 760.0 / fps,
        "render_thread_ms": 540.0 / fps,
        "gpu_ms": 880.0 / fps,
        "vram": {"used_mb": int(9100 + wobble(41.0, 350.0)), "budget_mb": 12000},
        "network": {"ping_ms": (160.0 if stumble else 38.0) + wobble(2.1, 4.0),
                    "packet_loss_percent": 2.5 if stumble else 0.0,
                    "bits_per_second_in": int(240_000 + wobble(4.7, 60_000.0)),
                    "bits_per_second_out": int(56_000 + wobble(5.9, 9_000.0))},
        "server": {"fps": server_fps, "min_frame_time_ms": 900.0 / server_fps,
                   "max_frame_time_ms": (2600.0 if stumble else 1400.0) / server_fps,
                   "hitch_count": 4 if stumble else 0},
        "universe_time_unix_ms": str(UNIVERSE_START_MS + int((t or 0.0) * 1000)),
        "shard_id": "sim_shard_010",
        "shard_name": "SIMULATOR 010",
    }


def _vehicle(s: dict, ship: Ship, wobble) -> dict:
    power = s["power"]
    faces = [s[side] for side in ("front", "back", "left", "right")[:ship.faces]]
    level = sum(faces) / len(faces) if faces else 0.0
    light = "ANNUNCIATOR_STATE_"

    def lamp(value: str) -> str:
        return light + (value if power else "OFF")

    shield_lamp = "MAJOR_ON" if level <= 0.0 else "MINOR_ON" if level < 0.25 else "NOMINAL"
    nav = s["master"] == "NAVIGATION"
    systems = {name: power and (s["powered"] is None or name in s["powered"])
               and not (nav and name in ("shield_generators", "shield_emitters")) for name in POWER_ORDER}
    fitted = {name: systems[name] for name in (ship.systems or POWER_ORDER)}
    systems = {name: fitted.get(name, False) for name in POWER_ORDER}
    frozen = s["frozen"]
    moving = s["speed"] > 0.5 and not frozen
    planet = s["planet"]
    # In flight the game's altitude and climb rate never sit still; the simulator lets them breathe the same way.
    airborne = moving and planet and not s["landed"]
    altitude = s["altitude"] + (wobble(3.7, min(6.0, s["speed"] * 0.03)) if airborne else 0.0) if planet else NO_PLANET
    return {
        "name": f"{ship.class_name}_{ship.serial}",
        "class_name": ship.class_name,
        "manufacturer": ship.manufacturer,
        "type": f"VEHICLE_TYPE_{ship.kind}",
        "lights_enabled": power and (s["lights"] if s["lights"] is not None else True),
        "doors": {"open_state": "DOOR_OPEN_STATE_CLOSED", "lock_state": "DOOR_LOCK_STATE_LOCKED"},
        "health": s["hull"],
        **({"shields": {"level": level if power else 0.0, "faces": faces if power else [0.0] * len(faces)}}
           if faces else {}),
        "master_mode": {"mode": f"VEHICLE_MASTER_MODE_{s['master']}", "spooled": power},
        "quantum_travel": {
            "state": f"QUANTUM_TRAVEL_STATE_{s['qt'] if power else 'OFF'}",
            "spool_ratio": s["spool"],
            "calibration_ratio": s["calib"],
            **({"destination": {"id": s["destination"].lower().replace(" ", "_"),
                                "display_name": s["destination"]}} if s["destination"] else {}),
            # Sent only while travelling, as in the recordings.
            **({"eta_seconds": s["distance"] / QUANTUM_SPEED, "remaining_distance_m": s["distance"]}
               if power and s["qt"] == "TRAVELING" else {}),
        },
        "power": fitted,
        # As recorded in December: a system's light goes out with it, and the weapons light reads MINOR_ON in
        # SCM (weapons armed) and NOMINAL in NAV, which is no fault.
        "annunciators": {
            "pwr": lamp("NOMINAL"),
            "wpn": lamp(("MINOR_ON" if not nav else "NOMINAL") if systems["weapons"] else "OFF"),
            "shld": lamp(shield_lamp if systems["shield_generators"] else "OFF"),
            "hit": lamp(s["hit"]), "misl": lamp(s["misl"]),
            "radr": lamp(s["radr"] if systems["sensors"] else "OFF"), "prox": lamp(s["prox"]),
            "cool": lamp(s["cool"]),
            "thr": lamp(s["thr"] if systems["engines"] or s["thr"] != "NOMINAL" else "OFF"),
            "qdrv": lamp("NOMINAL" if nav else "OFF"),
        },
        "flight": {
            "state": {"is_landed": s["landed"], "gear": f"VEHICLE_COMPONENT_DEPLOYMENT_STATE_{s['gear']}",
                      # In the real round the VTOL fans moved with the gear, a moment ahead of it.
                      "vtol": f"VEHICLE_COMPONENT_DEPLOYMENT_STATE_{s['gear']}"},
            "settings": {
                **{name: {"enabled": True, "active": active} for name, active in (
                    ("ifcs_coupled", s["coupled"]), ("ifcs_esp", True), ("ifcs_gravity_compensation", True),
                    ("ifcs_g_safe", True), ("ifcs_cruise_mode", False), ("ifcs_speed_limiter", True),
                    ("ifcs_stability", True), ("ifcs_core", True), ("ifcs_wind_compensation", True),
                    ("ifcs_command_behaviour", True))},
                "ifcs_proximity_assist": {"enabled": True, "active": s["landed"]},
                "ifcs_proximity_assist_landing": {"enabled": True, "active": s["landed"]},
                "ifcs_spacebreak_enables_boost": True, "advanced_hud_enabled_scm": True,
                "advanced_hud_enabled_nav": True, "advanced_hud_labels": True, "course_prediction": True,
                "ifcs_g_safe_disabled_by_boost": s["boosting"], "flight_light_amplification": False,
            },
            "instruments": {
                "speed": max(0.0, s["speed"] + (wobble(2.1, min(2.5, s["speed"] * 0.02)) if moving else 0.0)),
                "altitude": altitude,
                "radar_altitude": max(0.0, s["altitude"] - s["ground"]) if planet else NO_PLANET,
                "heading": (s["heading"] + (wobble(9.0, 3.0) if moving else 0.0)) % 360,
                "vertical_speed_indicator": (s["vsi"] + (wobble(1.9, 0.6) if airborne else 0.0)
                                             if planet and not s["landed"] else 0.0),
                "atmospheric_density": 1.2 * math.exp(-s["altitude"] / 8500.0) if planet else 0.0,
                "g_meter": {"current": 0.0 if frozen else max(0.0, s["g"] + (wobble(1.3, 0.05) if moving else 0.0)),
                            "max": s["gmax"]},
                "hydrogen_fuel": s["hydrogen"],
                "quantum_fuel": s["quantum_fuel"],
                "boost": {"reserves": s["boost"], "output": 0.83 if s["boosting"] else 0.0,
                          "engaged": s["boosting"], "critical": s["boost"] < 0.05},
            },
        },
    }


def _weapons(s: dict, ship: Ship, t: float | None) -> dict:
    power = s["power"]
    beat_no = int((t or 0.0) * 1.5)
    return {
        "settings": {"gimbals_locked": True, "staggered_fire": False, "precision_lines": True,
                     "use_single_pips": False, "use_lag_pips": True, "use_fading_pips": True, "magnified_ui": False},
        "preset_name": "All guns" if ship.weapons else "",
        "weapons": [
            {"name": f"{weapon}_{ship.serial + 35 + index}", "is_powered": power,
             # Firing, the guns take turns cooling down.
             "ready_to_fire": power and not (s["firing"] and (beat_no + index) % 3 == 0),
             "contained_in_preset": True}
            for index, weapon in enumerate(ship.weapons)
        ],
        "countermeasures": [
            {"type": "COUNTERMEASURE_TYPE_DECOY", "amount": int(round(s["decoys"]))},
            {"type": "COUNTERMEASURE_TYPE_NOISE", "amount": int(round(s["noise"]))},
        ],
    }


def _live_only(value, path: str = ""):
    """Only the fields the live game was seen sending (LIVE_PATHS)."""
    if isinstance(value, dict):
        kept = {}
        for key, item in value.items():
            child = _live_only(item, f"{path}.{key}" if path else key)
            if child is not None:
                kept[key] = child
        return kept or None
    if isinstance(value, list):
        items = [_live_only(item, path + "[]") for item in value]
        return [item for item in items if item is not None] if any(item is not None for item in items) else None
    return value if path in LIVE_PATHS else None


def frames(delay: float, start: float = 0.0, scenario: str = "tour", live: bool = False) -> list[tuple[float, dict]]:
    """A whole scenario as (time, frame) at 20 frames a second, for the tests: what the server streams."""
    line = timeline(scenario, delay)
    return [(start + tick / FRAMES_PER_SECOND, render(line.at(tick / FRAMES_PER_SECOND), tick / FRAMES_PER_SECOND,
                                                       live))
            for tick in range(int(line.duration * FRAMES_PER_SECOND))]



def _clamped(value):
    if isinstance(value, dict):
        return {key: _clamped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clamped(item) for item in value]
    if isinstance(value, float) and value > FLOAT_MAX:
        return FLOAT_MAX
    return value
