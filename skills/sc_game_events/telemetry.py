"""Star Citizen telemetry in the Star Citizen Events skill: which switch speaks for which event, which source speaks
when the game log and the telemetry see the same moment, and the short answers about the ship and the pilot.

Core reads the telemetry (services/sc_telemetry) and the skill gets it through `self.wingman.sc_telemetry`. The
answers are kept small: they go into the conversation on every tool call (Wingman's token rules).
"""
from __future__ import annotations

from skills.sc_game_events.notifications import _literal

INJURED_BELOW = 99.5
"""A maximum health below this means an untreated injury, as Core reads it (services/sc_telemetry/situation.py)."""

# Grouped by when a pilot wants to hear it, not by ship or pilot: the whole stream on at once floods the Wingman
# (tester feedback, 2026-11-02), and a group is what most users switch.
COMBAT = "telemetry_combat"
SHIP_ALERTS = "telemetry_ship_alerts"
FLIGHT = "telemetry_flight"
SURVIVAL = "telemetry_survival"
BODY = "telemetry_body"
WALLET = "telemetry_wallet"
SWITCHES: dict[str, tuple[str, tuple[str, ...]]] = {
    # react_<switch>: (the group it sits under, the telemetry events it speaks for)
    "tm_shields": (COMBAT, ("shields_low", "shields_down", "shields_restored")),
    "tm_under_fire": (COMBAT, ("under_fire",)),
    "tm_locked_on": (COMBAT, ("locked_on",)),
    "tm_countermeasures": (COMBAT, ("countermeasures_low", "countermeasures_empty")),
    "tm_power": (SHIP_ALERTS, ("powerplant_offline", "powerplant_online")),
    "tm_engines": (SHIP_ALERTS, ("engines_damaged", "engines_offline")),
    "tm_weapons": (SHIP_ALERTS, ("weapons_unavailable",)),
    "tm_boost": (SHIP_ALERTS, ("boost_depleted",)),
    "tm_hydrogen": (SHIP_ALERTS, ("hydrogen_low",)),
    "tm_proximity": (SHIP_ALERTS, ("proximity_warning",)),
    "tm_landing": (FLIGHT, ("landed", "took_off")),
    "tm_location": (FLIGHT, ("location_changed",)),
    "tm_jurisdiction": (FLIGHT, ("jurisdiction_changed",)),
    "tm_crime_stat": (FLIGHT, ("crime_stat_changed",)),
    "tm_objective": (FLIGHT, ("objective_changed",)),
    "tm_jump": (FLIGHT, ("jump_started", "jump_finished")),
    "tm_vehicle": (FLIGHT, ("vehicle_changed", "ground_vehicle_entered")),
    "tm_gear": (FLIGHT, ("gear_deployed", "gear_retracted")),
    "tm_quantum_mode": (FLIGHT, ("quantum_mode_on", "quantum_mode_off")),
    "tm_health": (SURVIVAL, ("health_low",)),
    "tm_down": (SURVIVAL, ("player_down", "player_died", "respawned")),
    "tm_oxygen": (SURVIVAL, ("oxygen_low", "not_breathable")),
    "tm_exhausted": (BODY, ("exhausted",)),
    "tm_hunger_thirst": (BODY, ("hunger_low", "thirst_low")),
    "tm_intoxicated": (BODY, ("intoxicated",)),
    "tm_wallet": (WALLET, ("uec_changed",)),
}
"""Off by default (default_config.yaml): the body-needs group, location changes (as in the game log's group), and
landing gear and quantum mode, which come on every flight. Flight and wallet stay on: the quantum arrival and money pick a source, and the picked one speaks even while
its switch is off, so turning them off would silence the game log's line too."""

LOG = "log"
TELEMETRY = "telemetry"
SOURCES: dict[str, tuple[str, frozenset[str], frozenset[str]]] = {
    # source_<topic>: (the better one by default, the game log's events, the telemetry's events)
    # The log names the item and the amount; the telemetry only sees the balance move.
    "source_money": (LOG, frozenset({
        "shop_buy", "shop_sell", "commodity_buy", "commodity_sell", "reward_earned", "fined", "money_sent",
        "transaction_complete",
    }), frozenset({"uec_changed"})),
    # The log names the ship on every boarding; the telemetry only notices a different ship.
    "source_boarding": (LOG, frozenset({"ship_entered", "ship_exited"}),
                        frozenset({"vehicle_changed", "ground_vehicle_entered"})),
    # The game's own warning; hydrogen low was never seen live in the field test.
    "source_fuel": (LOG, frozenset({"fuel_low"}), frozenset({"hydrogen_low"})),
    # The telemetry sees the jump start and end to the second; the log only the arrival.
    "source_quantum_arrival": (TELEMETRY, frozenset({"qt_arrived"}), frozenset({"jump_started", "jump_finished"})),
    # The telemetry sees a death and the respawn, both tested live; it tells being downed only from the log's
    # Incapacitated notice, so a death (player_died) is not in this pair and always comes from the telemetry.
    # Both know the same, so the telemetry goes first; see TELEMETRY_FIRST for what the log adds.
    "source_location": (TELEMETRY, frozenset(["location_arrived", "location_change", "location_departed"]), frozenset({"location_changed"})),
    "source_jurisdiction": (TELEMETRY, frozenset(["jurisdiction_change"]), frozenset({"jurisdiction_changed"})),
    "source_crime_stat": (TELEMETRY, frozenset(["crimestat_increased"]), frozenset({"crime_stat_changed"})),
    # The telemetry knows only the tracked contract, and it skipped an objective the log had (live test 2027-01-01). Its
    # contract_id is the log's contractDefinitionId, not the MissionId: two contracts of the same kind share it. Only the
    # log's CreateMarker line has both ids, and Core does not read that line, so it cannot be told yet which of the log's
    # objectives the telemetry means.
    "source_objective": (LOG, frozenset(["mission_objective_new", "objective_new"]), frozenset({"objective_changed"})),
    "source_down": (TELEMETRY, frozenset({"incapacitated"}), frozenset({"player_down"})),
}
TELEMETRY_FIRST = ("source_location", "source_jurisdiction", "source_crime_stat")
"""Picking the telemetry here does not silence the log: it is heard where the telemetry says nothing, as for the first
place after the login (the telemetry's first value is its starting point, not a change) or on leaving a place. One
moment is said once (LOG_WAITS_S, SAME_MOMENT_S in main.py)."""
TOPIC_OF: dict[str, str] = {kind: topic for topic in TELEMETRY_FIRST for kinds in SOURCES[topic][1:] for kind in kinds}
REPORTS: dict[str, str] = {
    # What the line is written from, instead of Core's short report. The small model rewrote "The quantum jump
    # has started." as "Quantum drive spooling.", "Boost is nearly empty." as "Fuel reserves are critically low"
    # and "The pilot is down." as "Life support has been patched" (live test 2026-11-03). So each report says
    # what it is, and what it is not where a swap was seen. It names "the user": a report to "you" made the
    # speaker take it as itself ("My left arm ...", "Laura, your Drake Clipper ...").
    "powerplant_offline": "The user's ship: the powerplant just went offline.",
    "powerplant_online": "The user's ship: the powerplant is online.",
    "engines_damaged": "The user's ship: the engines are damaged.",
    "engines_offline": "The user's ship: the engines are switched off or offline.",
    "location_changed": "The user is now at {place}.",
    "jurisdiction_changed": "The user entered the jurisdiction of {place}.",
    "crime_stat_changed": "The user’s CrimeStat is now {rating}.",
    "objective_changed": "The user’s current objective is {objective}.",
    "shields_low": "The user’s shields are at {percent}%.",
    "shields_down": "The user's ship: the shields are down.",
    "shields_restored": "The user's ship: the shields are back up.",
    "weapons_unavailable": "The user's ship: the weapons have no power.",
    "boost_depleted": "The user's ship: the boost reserve is nearly empty. This is boost, NOT fuel: fuel is fine.",
    "hydrogen_low": "The user's ship: hydrogen fuel is low, {percent} percent.",
    "landed": "The user's ship has landed.",
    "took_off": "The user's ship took off.",
    "gear_deployed": "The user's ship: the landing gear is down.",
    "gear_retracted": "The user's ship: the landing gear is up.",
    "quantum_mode_on": "The user's ship switched to quantum mode. No jump yet.",
    "quantum_mode_off": "The user's ship left quantum mode.",
    "jump_started": "The user is in quantum travel now: the jump is already under way, the spool-up is over.",
    "jump_finished": "The user's quantum jump is over: they have arrived.",
    "proximity_warning": "Collision warning: the user's ship is very close to something. A warning only, no hit.",
    "vehicle_changed": "The user is now in {vehicle}.",
    "under_fire": "The user's ship is taking hits.",
    "locked_on": "Something has the user's ship targeted. This is no missile warning.",
    "countermeasures_low": "The user's ship: {kind} countermeasures are running low, {count} left.",
    "countermeasures_empty": "The user's ship: {kind} countermeasures are used up.",
    "ground_vehicle_entered": "The user is now in {vehicle}.",
    "health_low": "The user's health is low: {percent} percent.",
    "player_down": "The user is down and needs help. They are NOT stable or healed.",
    "player_died": "The user has died. They are NOT down or waiting for help: they will respawn.",
    "respawned": "The user has respawned.",
    "oxygen_low": "The user's oxygen is low: {percent} percent.",
    "not_breathable": "The air around the user is not breathable. This is the outside air, not a ship system.",
    "exhausted": "The user is out of breath.",
    "hunger_low": "The user is getting hungry.",
    "thirst_low": "The user is getting thirsty.",
    "intoxicated": "The user is getting drunk.",
    "uec_changed": "The user's wallet changed by {delta} aUEC, now {balance} aUEC.",
}


class _Unknown(dict):
    def __missing__(self, key: str) -> str:
        return "unknown"


def report(event) -> str:
    """The plain report for a telemetry event; Core's own text for an event this table doesn't know yet.
    Strings in the event's data come from the game and are bounded like the log's (`_literal`)."""
    wording = REPORTS.get(event.type)
    if not wording:
        return event.text
    data = {k: _literal(v) if isinstance(v, str) else v for k, v in event.data.items()}
    if event.type == "jump_started" and data.get("destination"):
        wording += " Destination: {destination}."
    if event.type == "jump_finished" and data.get("aborted"):
        wording = JUMP_CUT_SHORT
    return wording.format_map(_Unknown(data))


def ship_name(vehicle: dict) -> str:
    """"Clipper (Drake)" from the class name DRAK_Clipper, as the status tool says it; bounded."""
    name = _literal(vehicle.get("class_name") or "").replace("_", " ")
    maker = _literal(vehicle.get("manufacturer") or "")
    if maker and name.split(" ", 1)[0].upper() == name.split(" ", 1)[0]:
        name = name.split(" ", 1)[1] if " " in name else name
    return f"{name} ({maker})" if maker else name


MODE_WORDS = {"on_foot": "on foot", "ship": "in a ship's pilot seat", "turret": "in a turret",
              "ground_vehicle": "on a ground vehicle"}
# The radar light: something has the ship targeted, which is no missile warning. The id stays for cockpits and skills.
ACTIVITY_WORDS = {"weapons_lock": "targeted by something"}
SITUATION_WORDS = {"combat": "in a fight", "quantum": "in NAV mode or quantum travel",
                   "landing": "taking off or landing"}


def player_line(player: dict | None, now: float) -> str | None:
    """Core's verdict on what the user is doing (sc_telemetry.situation()), as one sentence for every line and
    answer; None without one. An activity Core adds later still reads, as plain words."""
    if not player or not player.get("mode"):
        return None
    words = [MODE_WORDS.get(player["mode"], str(player["mode"]).replace("_", " "))]
    if player.get("situation"):
        words.append(SITUATION_WORDS.get(player["situation"], str(player["situation"]).replace("_", " ")))
    line = "Core reads the user as " + ", ".join(words)
    if player.get("activity"):
        activity = str(player["activity"])
        line += ", right now: " + ACTIVITY_WORDS.get(activity, activity.replace("_", " "))
        since = player.get("activity_since")
        if since is not None and now - since >= 1:
            line += f" (for {round(now - since)} s)"
    return line + "."


def ship_status(state: dict) -> str:
    """One live sentence about the ship for every line, so the model has a current state to go by instead of
    its own last lines: landed / flying / in a jump, power, warnings."""
    vehicle, derived = state.get("vehicle") or {}, state.get("derived") or {}
    if derived.get("in_jump"):
        motion = "in a quantum jump"
    else:
        motion = "landed" if vehicle.get("landed") else "flying"
    off = _power_off(vehicle)
    power = "power all on" if not off else "power off: " + ", ".join(off)
    warnings = _warnings(vehicle.get("lights") or {}, vehicle.get("type", ""))
    return f"Ship now: {motion}, {power}, " + (", ".join(warnings) if warnings else "no warnings") + "."


def whereabouts(state: dict | None) -> str | None:
    """On foot or in which ship, as the telemetry sees it now; None when it can't tell.

    The game log keeps the pilot aboard until they leave the ship's voice channel, which can take all session
    ("Drake Clipper systems stable" while on foot, live test 2026-11-03), so the telemetry wins when it is live.
    """
    if not state:
        return None
    vehicle = state.get("vehicle")
    locomotion = (state.get("player") or {}).get("locomotion")
    if vehicle:
        return f"The user is aboard the {ship_name(vehicle)}. {ship_status(state)}"
    if locomotion == "on_foot":
        return "The user is on foot, not in a ship."
    if locomotion == "eva":
        return "The user is floating in space in a suit (EVA), not in a ship."
    if locomotion == "seated":
        # A ship's frame arrives 6-9 s after sitting down, a ground vehicle never sends one, and a ship's can
        # drop out mid-flight (2026-11-29).
        return "The user is seated in a vehicle; there are no ship readouts right now, so which one is not known."
    return None


def live_place(state: dict | None) -> dict | None:
    """The place as a line and its jurisdiction ("" outside any); None when the telemetry names no place."""
    state = state or {}
    location = (state.get("player") or {}).get("location") or {}
    names = [name for place in location.get("hierarchy") or [] if (name := _literal(place.get("display_name", "")))]
    if not names:
        return None
    system = f"in the {names[0]} system"  # Outermost first.
    if (state.get("derived") or {}).get("in_jump"):
        line = f"In a quantum jump, {system}"
    elif len(names) == 1:
        line = f"Now {system}"
    else:
        line = f"Now at: {names[-1]}, {system}"
    return {"line": line, "jurisdiction": _literal((location.get("jurisdiction") or {}).get("display_name") or "")}


NOT_LIVE = {
    "waiting": "The game sends no telemetry: it is not running, or it was started before telemetry was switched on.",
    "game_without_telemetry": "Enable Game Telemetry in the Star Citizen Comms options.",
    "passphrase_missing": "Copy the game passphrase into Wingman's Star Citizen settings.",
    "passphrase_wrong": "Check the game passphrase in Wingman's Star Citizen settings.",
    "passphrase_pending": "The game has not supplied a passphrase yet.",
    "connected": "Connected to Star Citizen, but no data yet: the pilot is in a menu or loading.",
    "incompatible": "Star Citizen answers in a way Wingman does not know. A game patch probably changed the "
                    "telemetry; a Wingman update will follow.",
    "unavailable": "This Wingman cannot read Star Citizen telemetry. Please report it.",
}


def not_live(state: str) -> str:
    """Why there is nothing to tell, by the telemetry status."""
    return NOT_LIVE.get(state, "No telemetry from Star Citizen right now.")


PERFORMANCE_OFF = ("Star Citizen does not report how it runs. The user can switch that on in the game's options: "
                   "Game Telemetry Debug Info.")
PERFORMANCE_TOLD = ("fps", "frame_ms", "gpu_ms", "vram", "ping", "packet_loss", "server_fps", "server_frame_max",
                    "server_hitches")
"""The numbers worth a sentence; the rest (thread times, data rates) only fill the answer."""


def performance_summary(trends: dict) -> str | None:
    """How the game runs now and over the time the trends cover, from sc_telemetry.performance(). None when the
    game reports nothing of it."""
    if trends.get("state") != "reporting":
        return None
    lines = [f"How Star Citizen runs right now (lowest to highest over the last {trends['seconds']:.0f} s):"]
    for entry in trends["series"]:
        if entry["id"] not in PERFORMANCE_TOLD or entry["number"] is None:
            continue
        line = f"{entry['long_label']}: {entry['value']}"
        if entry["id"] == "vram" and entry.get("limit"):
            line += f" of {entry['limit']:,.0f} MB"
        elif entry["minimum"] is not None and entry["minimum"] != entry["maximum"]:
            digits = entry["precision"]
            line += f" ({entry['minimum']:.{digits}f} to {entry['maximum']:.{digits}f})"
        lines.append(line)
    if trends.get("shard"):
        lines.append(f"Shard: {_literal(trends['shard'])}")
    if trends.get("universe_time"):
        lines.append(f"Date and time in the game's universe: {trends['universe_time']}")
    return "\n".join(lines)


ROUTINE_GROUPS = {
    # Shared with the log's, so crossing borders is not said more often than before.
    "jurisdiction_changed": "zone",
    # Every flight: paced like the log's routine lines (routine_gap_minutes).
    "gear_deployed": "flight",
    "gear_retracted": "flight",
    "quantum_mode_on": "flight",
    "quantum_mode_off": "flight",
}

LIGHT_MEANINGS = {
    "qdrv": {"nominal": "quantum mode active"},
    "thr": {"off": "engines off", "minor_on": "engines damaged", "major_on": "engines starting, failing or in a jump"},
    "shld": {"off": "shields off", "major_on": "shields down or recharging"},
    "prox": {"minor_on": "close to something", "major_on": "collision danger"},
    # MINOR stays on with every gun ready to fire (PTU capture, 2026-12-18): it is no warning.
    "wpn": {"major_on": "weapons unavailable"},
    "hit": {"major_flashing": "taking hits", "major_on": "taking hits"},
    "radr": {"major_on": "being targeted", "off": "radar off"},
}
SETTING_NAMES = {"ifcs_coupled": "coupled", "ifcs_esp": "ESP", "ifcs_g_safe": "G-safe",
                 "ifcs_speed_limiter": "speed limiter", "ifcs_cruise_mode": "cruise",
                 "ifcs_gravity_compensation": "gravity compensation"}


JUMP_CUT_SHORT = ("The user's quantum jump was cut short before the destination: they dropped out on the way and "
                  "have NOT arrived.")
OPEN_VEHICLES = frozenset({"gravlev"})
"""Vehicle types with no cabin and no shields: a hover bike sends neither, and that is not a system switched off."""
NOT_ON_OPEN_VEHICLES = frozenset({"life_support", "shield_generators", "shield_emitters"})


def _warnings(lights: dict, vehicle_type: str = "") -> list[str]:
    return [meaning for light, meanings in LIGHT_MEANINGS.items()
            if (meaning := meanings.get(lights.get(light, "")))
            and not (light == "shld" and vehicle_type in OPEN_VEHICLES)]


def _power_off(vehicle: dict) -> list[str]:
    """The power groups that are off, in words; without the ones this kind of vehicle does not have."""
    missing = NOT_ON_OPEN_VEHICLES if vehicle.get("type") in OPEN_VEHICLES else frozenset()
    return [flag.replace("_", " ") for flag, on in (vehicle.get("power") or {}).items()
            if not on and flag != "gravity_generators" and flag not in missing]


def ship_summary(state: dict, log_ship: str = "") -> str:
    """`log_ship`: the ship the game log last saw the user board, named when the telemetry sends none."""
    vehicle = state.get("vehicle")
    player = state.get("player") or {}
    if vehicle is None:
        if player.get("locomotion") == "seated":
            # Never guess the kind of vehicle from the gap: it also happens in a ship's pilot seat
            # (Terrapin Medic, power on, 2026-11-29).
            boarded = f" The game log last saw the pilot board: {log_ship}." if log_ship else ""
            return ("Seated, but there are no ship readouts right now, so speed, power and warnings are "
                    "unknown. Do NOT conclude which vehicle this is from that." + boarded)
        return "Not in a ship's seat, so there is no ship telemetry."
    instr, derived = vehicle["instruments"], state["derived"]
    name = _literal(vehicle.get("display_name") or vehicle["class_name"].replace("_", " "))
    lines = [f"Ship: {name}" + (f" ({vehicle['manufacturer']})" if vehicle["manufacturer"] else "")]
    if vehicle.get("shields") is not None:
        lines.append(f"Shields {vehicle['shields']['level']:.0%}.")
    if vehicle.get("health") is not None:
        lines.append(f"Ship health {vehicle['health']:.0%}.")
    if instr.get("quantum_fuel") is not None:
        lines.append(f"Quantum fuel {instr['quantum_fuel']:.0%}.")
    if vehicle.get("master_mode"):
        mode = vehicle["master_mode"].get("mode", "")
        if isinstance(mode, str):
            lines.append("Master mode " + mode.removeprefix("VEHICLE_MASTER_MODE_") + ".")
    if derived.get("in_jump"):
        lines.append("In a quantum jump.")
        travel = vehicle.get("quantum_travel") or {}
        if destination := travel.get("destination", {}).get("display_name"):
            lines.append("Destination " + _literal(destination) + ".")
        if "eta_seconds" in travel:
            lines.append(f"ETA {travel['eta_seconds']:.0f} seconds.")
    elif vehicle["landed"]:
        lines.append("Landed.")
    else:
        lines.append(f"Speed {instr['speed']:.0f} m/s.")
    if derived.get("in_planet_frame"):
        flight = [f"altitude {instr['altitude']:,.0f} m"]
        if derived.get("radar_valid"):
            flight.append(f"{instr['radar_altitude']:,.0f} m above ground")
        if derived.get("heading_valid"):
            flight.append(f"heading {instr['heading']:.0f}°")
        flight.append(f"vertical {instr['vertical_speed']:+.0f} m/s")
        lines.append(", ".join(flight).capitalize() + ".")
    elif not vehicle["landed"] and not derived.get("in_jump"):
        # No planet altitude is sent in space, and none inside a station or above an asteroid either.
        if instr.get("radar_altitude_sent"):
            lines.append(f"{instr['radar_altitude']:,.0f} m above the surface below (no planet altitude).")
        else:
            lines.append("No planet altitude or heading: in space, or inside a station.")
    # A reading the game did not send is left out: it is not 0.
    gauges = ([f"hydrogen {instr['hydrogen_fuel'] * 100:.0f}%"] if instr.get("hydrogen_sent") else []) + [
        f"boost {instr['boost_reserves'] * 100:.0f}%" + (" (low)" if instr["boost_critical"] else "")] + (
        [f"g {instr['g']:.1f}"] if instr.get("g_sent") else [])
    lines.append(", ".join(gauges).capitalize() + ".")
    on = [label for key, label in SETTING_NAMES.items() if vehicle["settings"][key]["active"]]
    lines.append("Active: " + (", ".join(on) if on else "none")
                 + (f"; gear {vehicle['gear']}" if vehicle["gear"] != "unspecified" else "")
                 + ("; lights on" if vehicle["lights_on"] else "") + ".")
    off = _power_off(vehicle)
    lines.append("Power: " + ("all on" if not off else "off: " + ", ".join(off)) + ".")
    warnings = _warnings(vehicle["lights"], vehicle["type"])
    lines.append("Warnings: " + (", ".join(warnings) if warnings else "none") + ".")
    weapons = state.get("weapons")
    if weapons:
        ready = sum(1 for w in weapons["weapons"] if w["ready"])
        cms = weapons["countermeasures"]
        lines.append(f"Weapons ready {ready}/{len(weapons['weapons'])}"
                     + (", gimbals locked" if weapons["gimbals_locked"] else "")
                     + f"; decoys {cms['decoy']['count']}, noise {cms['noise']['count']}.")
    return "\n".join(lines)


def injury_list(injuries: dict) -> str:
    """'left arm (Minor) tier 3, torso (Severe) tier 1' from the game log's injuries."""
    def one(part: str, info: dict) -> str:
        name = "".join(f" {c.lower()}" if c.isupper() else c for c in _literal(part))
        tier = f" tier {info['tier']}" if info.get("tier") else ""
        return f"{name} ({_literal(info.get('severity'))}){tier}"

    return ", ".join(one(part, info) for part, info in injuries.items())


def _injuries(health_max: float, log_state: dict | None) -> str:
    """The health gauge can be full with an injury: only the game log names them. An untreated one also lowers the
    maximum health (95.2 and 90.6 with arm injuries), which tells of one the log does not have."""
    if injuries := (log_state or {}).get("injuries"):
        return f"Injuries: {injury_list(injuries)}."
    if 0 < health_max < INJURED_BELOW:
        return "Injuries: none logged, but the maximum health is lowered: an untreated injury is likely."
    return "Injuries: not known, there is no game log to read them from." if log_state is None else "Injuries: none logged."


def player_summary(state: dict, log_state: dict | None = None) -> str:
    """`log_state`: the game log's state, None when it is not read."""
    player = state.get("player")
    if not player:
        return "No player telemetry yet (it starts once the player has spawned)."
    derived = state.get("derived", {})
    where = {"on_foot": "on foot", "eva": "in EVA", "seated": "seated"}.get(player["locomotion"], "unknown")
    lines = [f"Player {where}" + (f", role {player['crew_role']}" if player["crew_role"] != "unspecified" else "")
             + "."]
    if derived.get("player_down"):
        lines.append("Down or dead (health 0).")
    else:
        lines.append(f"Health {player['health_fraction'] * 100:.0f}%, heart rate {player['heart_rate']:.0f} bpm.")
    lines.append(_injuries(player.get("health_max", 0.0), log_state))
    lines.append(f"Hunger {player['hunger_fraction'] * 100:.0f}%, thirst {player['thirst_fraction'] * 100:.0f}%, "
                 f"oxygen {player['oxygen_fraction'] * 100:.0f}%"
                 + (f", intoxication {player['intoxication']}" if player["intoxication"] else "") + ".")
    if player["environment_known"]:
        lines.append(f"Outside {player['outside_temperature']:.0f} °C, air "
                     + ("breathable" if player["breathable"] else "NOT breathable")
                     + f", gravity {player['gravity']:.1f} g.")
    if "crime_stat" in player:
        lines.append(f"CrimeStat {player['crime_stat']}.")
    location = player.get("location") or {}
    places = [_literal(place.get("display_name", "")) for place in location.get("hierarchy", [])]
    if places:
        lines.append("Location: " + " / ".join(places) + ".")
    if jurisdiction := location.get("jurisdiction", {}).get("display_name"):
        lines.append("Jurisdiction: " + _literal(jurisdiction) + ".")
    lines.append(f"Wallet {player['uec_balance']:,} aUEC.")
    return "\n".join(lines)
