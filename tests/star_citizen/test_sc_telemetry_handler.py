"""The handler replayed on real recorded moments from the field test (Star Citizen 4.10.2, October 2026)."""
import itertools
import time

from services.sc_telemetry.handler import Handler
from services.sc_telemetry.normalize import normalize
from tests.star_citizen.telemetry import (
    ids,
    load_frames,
    replay,
)


def _clock(date: str, clock: str) -> float:
    return time.mktime(time.strptime(f"{date} {clock}", "%Y-%m-%d %H:%M:%S"))


# --- normalisation -------------------------------------------------------------------------------------------


def test_missing_fields_read_as_defaults():
    state = normalize({"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT", "uec_balance": "42"}}})
    assert state["player"]["locomotion"] == "on_foot"
    assert state["player"]["uec_balance"] == 42
    assert state["player"]["health"] == 0.0
    assert state["vehicle"] is None


def test_ship_identity_comes_from_name_and_class():
    vehicle = {"state": {"name": "DRAK_Cutter_907038284543", "class_name": "DRAK_Cutter",
                         "type": "VEHICLE_TYPE_SPACESHIP"}}
    ship = normalize({"vehicle": vehicle})["vehicle"]
    assert ship["instance_id"] == "907038284543"
    assert ship["class_name"] == "DRAK_Cutter"
    assert ship["manufacturer"] == "Drake"
    assert ship["power"]["engines"] is False  # missing power flag = off


def test_heading_needs_a_planet_frame():
    space = normalize({"vehicle": {"state": {"flight": {"instruments": {"altitude": 3.4028235e38, "heading": 140}}}}})
    planet = normalize({"vehicle": {"state": {"flight": {"instruments": {"altitude": 1523.4, "heading": 304.28}}}}})
    assert space["derived"]["in_planet_frame"] is False and space["derived"]["heading_valid"] is False
    assert planet["derived"]["in_planet_frame"] is True and planet["derived"]["heading_valid"] is True


def test_an_unknown_value_from_a_newer_game_keeps_the_frame():
    # proto3 enums are open: a value the schema lacks arrives as its number.
    state = normalize({"actor": {"state": {"locomotion": 9, "uec_balance": "7"}},
                       "vehicle": {"state": {"name": "DRAK_Cutter_1", "annunciators": {"shld": 12}}}})
    assert state["player"]["locomotion"] == "unknown_9"
    assert state["player"]["uec_balance"] == 7
    assert state["vehicle"]["lights"]["shld"] == "unknown_12"
    assert state["broken"] == []


def test_a_part_that_cannot_be_read_leaves_the_rest():
    state = normalize({"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT"}},
                       "weapons": {"countermeasures": [{"type": "COUNTERMEASURE_TYPE_DECOY", "amount": "lots"}]}})
    assert state["player"]["locomotion"] == "on_foot"
    assert state["weapons"] is None
    assert state["broken"] and state["broken"][0].startswith("weapons")


def test_radar_altitude_equal_to_altitude_is_no_reading():
    state = normalize({"vehicle": {"state": {"flight": {"instruments": {"altitude": 1606.0,
                                                                         "radar_altitude": 1606.0}}}}})
    assert state["derived"]["radar_valid"] is False


# --- recorded moments --------------------------------------------------------------------------------------------


def test_planet_yaw_heading_follows_the_nose():
    _, _, states = replay(load_frames("planet_yaw_2026-10-26.jsonl"))
    headings = [s["vehicle"]["instruments"]["heading"] for _, s in states if s["derived"]["heading_valid"]]
    assert abs(headings[0] - 304.28) < 0.5
    assert abs(headings[-1] - 40.52) < 0.5


def test_planet_arrival_makes_heading_valid():
    _, _, states = replay(load_frames("planet_arrival_2026-10-26.jsonl"))
    before = [s for t, s in states if t < _clock("2026-10-26", "22:33:30")]
    after = [s for t, s in states if t > _clock("2026-10-26", "22:33:45")]
    assert not any(s["derived"]["heading_valid"] for s in before)
    assert all(s["derived"]["in_planet_frame"] for s in after)


def test_quantum_jump_is_detected_and_heading_is_not_trusted():
    _, events, states = replay(load_frames("vulture_jump_2026-10-27.jsonl"))
    assert ids(events).count("jump_started") == 1
    jumping = [s for _, s in states if s["derived"]["in_jump"]]
    assert jumping and not any(s["derived"]["heading_valid"] for s in jumping)


def test_module_separation_and_docking_change_the_vehicle():
    _, events, _ = replay(load_frames("module_separation_2026-10-27.jsonl"))
    changes = [e.data["vehicle"] for e in events if e.type == "vehicle_changed"]
    assert changes == ["DRAK Command Module", "DRAK Ironclad"]


def test_eva_flicker_at_the_door_is_smoothed():
    _, _, states = replay(load_frames("eva_door_2026-10-27.jsonl"))
    seen = [s["player"]["locomotion"] for _, s in states]
    flips = sum(1 for a, b in itertools.pairwise(seen) if a != b)
    assert flips <= 3  # seated -> on foot -> eva, not dozens of flips
    assert seen[-1] == "eva"


def test_combat_reports_hits_shields_engines_lock_and_powerplant():
    _, events, _ = replay(load_frames("combat_2026-10-28.jsonl"))
    found = ids(events)
    for expected in ("proximity_warning", "locked_on", "under_fire", "shields_down", "engines_damaged",
                     "powerplant_offline"):
        assert expected in found, expected


def test_being_targeted_claims_no_missile():
    """The radar light says that something has the ship targeted. In the recorded fight the missile light stayed out."""
    from services.sc_telemetry.cockpit import TELEMETRY_WORDS, CockpitWatch
    from skills.sc_game_events.telemetry import report

    handler, watch, alerts, events = Handler(), CockpitWatch(), {}, []
    for t, frame in load_frames("combat_2026-10-28.jsonl"):
        events.extend(handler.update(frame, t))
        assert handler.state["vehicle"]["lights"]["misl"] == "nominal"
        watch.update(handler.state, t, handler)
        alerts.update({alert["id"]: alert["text"] for alert in watch.alerts})
    assert "locked_on" in alerts and "missile_inbound" not in alerts
    targeted = next(event for event in events if event.type == "locked_on")
    for text in (alerts["locked_on"], TELEMETRY_WORDS["locked_on"][1], targeted.text):
        assert "targeted" in text and "lock" not in text.lower() and "missile" not in text.lower(), text
    assert "lock" not in report(targeted) and "no missile warning" in report(targeted)


def test_grenade_then_respawn():
    # Health at 0 with no word from the Game.log that the player is only downed: a death.
    _, events, _ = replay(load_frames("grenade_respawn_2026-10-28.jsonl"))
    found = ids(events)
    assert found.count("health_low") == 1
    assert found.count("player_died") == 1 and "player_down" not in found
    assert found.count("respawned") == 1
    assert found.index("health_low") < found.index("player_died") < found.index("respawned")


def test_health_at_zero_is_downed_only_when_the_game_log_says_incapacitated():
    def pilot(health: float) -> dict:
        return {"actor": {"vitals": {"health": {"max": 100.0} | ({"current": health} if health else {})}}}

    frames = [(0.0, pilot(100.0)), (2.0, pilot(0.0)), (9.0, pilot(0.0)), (30.0, pilot(100.0)), (31.0, pilot(100.0))]
    handler = Handler()
    died = [event.type for t, frame in frames for event in handler.update(frame, t)]
    assert died == ["player_died", "respawned"]
    handler = Handler()
    downed = []
    for t, frame in frames:
        if t == 2.0:
            handler.mark_downed(3.0)  # the log line comes a moment after the health reached 0
        downed += [event.type for event in handler.update(frame, t)]
        if t == 9.0:
            assert handler.state["derived"]["player_down"] and not handler.state["derived"]["player_dead"]
    assert downed == ["player_down", "respawned"]


def test_countermeasure_burst_size_is_learnt():
    recorded = load_frames("countermeasures_2026-10-28.jsonl")
    handler, _, _ = replay(recorded)
    last = {cm["type"]: cm.get("amount", 0) for cm in recorded[-1][1]["weapons"]["countermeasures"]}
    cms = handler.state["weapons"]["countermeasures"]
    assert cms["decoy"]["count"] == last["COUNTERMEASURE_TYPE_DECOY"] < 96 and cms["decoy"]["burst"] == 2
    assert cms["noise"]["count"] == last["COUNTERMEASURE_TYPE_NOISE"] == 4 and cms["noise"]["burst"] == 2


def test_ursa_sends_no_vehicle_frame():
    handler, events, _ = replay(load_frames("ursa_2026-10-28.jsonl"))
    assert handler.state["vehicle"] is None
    assert handler.state["player"]["locomotion"] == "seated"
    assert handler.state["weapons"]["weapons"]
    assert not [e for e in events if e.type == "vehicle_changed"]
    assert [e.data["vehicle"] for e in events if e.type == "ground_vehicle_entered"] == ["RSI Ursa Rover"]


def test_boarding_a_ship_is_not_mistaken_for_a_ground_vehicle():
    # The Ironclad's vehicle frame arrived 6-9 s after sitting down in each seat.
    _, events, _ = replay(load_frames("module_separation_2026-10-27.jsonl"))
    assert "ground_vehicle_entered" not in ids(events)


def test_sprint_exhaustion():
    _, events, _ = replay(load_frames("sprint_2026-10-27.jsonl"))
    assert ids(events).count("exhausted") == 1


def test_power_restart():
    _, events, _ = replay(load_frames("power_restart_2026-10-27.jsonl"))
    found = ids(events)
    assert "powerplant_offline" in found and "powerplant_online" in found
    assert found.index("powerplant_offline") < found.index("powerplant_online")


def _ship(gear: str, prox: str) -> dict:
    return {"vehicle": {"state": {
        "name": "DRAK_Cutter_907038284543", "class_name": "DRAK_Cutter",
        "annunciators": {"prox": f"ANNUNCIATOR_STATE_{prox.upper()}"},
        "power": {"powerplants": True, "engines": True},
        "flight": {"instruments": {"altitude": 900.0, "g_meter": {"current": 1.0}},
                   "state": {"gear": f"VEHICLE_COMPONENT_DEPLOYMENT_STATE_{gear.upper()}"}}}}}


def test_no_proximity_warning_with_the_gear_down():
    """Landing is meant to be close (user, 2026-10-30); with the gear up the warning still fires."""
    handler = Handler()
    fired = []
    frames = [(0.0, _ship("deployed", "nominal"))]
    frames += [(1.0 + i * 0.2, _ship("deployed", "major_on")) for i in range(10)]
    for gear in ("retracting", "deploying"):
        frames += [(frames[-1][0] + 0.2, _ship(gear, "major_on"))]
    for t, frame in frames:
        fired += ids(handler.update(frame, t))
    assert "proximity_warning" not in fired
    for i in range(10):
        fired += ids(handler.update(_ship("retracted", "major_on"), 10.0 + i * 0.2))
    assert "proximity_warning" in fired


def test_radar_requires_both_readings_in_a_planet_frame():
    for instruments, valid in [
        ({"altitude": 900}, False),
        ({"radar_altitude": 100}, False),
        ({"altitude": 3.4028235e38, "radar_altitude": 100}, False),
        ({"altitude": 900, "radar_altitude": 100}, True),
    ]:
        state = normalize({"vehicle": {"state": {"flight": {"instruments": instruments}}}})
        assert state["derived"]["radar_valid"] is valid


def test_missing_samples_cancel_pending_transitions_without_losing_confirmed_state():
    from services.sc_telemetry.schema import to_dict
    from tests.star_citizen.telemetry import to_message

    handler = Handler()
    down = {"power": {"powerplants": True, "engines": True},
            "annunciators": {"shld": "ANNUNCIATOR_STATE_MAJOR_ON"}}
    restored = {"power": {}, "annunciators": {"shld": "ANNUNCIATOR_STATE_NOMINAL"}}
    for t, sample, expected in [
        (0, {}, []),
        (1, down, []),  # first known readings set the baseline silently
        (3, down, []),
        (4, restored, []),
        (4.5, {}, []),
        (8, {}, []),
        (9, restored, []),
        (10.1, restored, ["powerplant_offline"]),
        (11, {"annunciators": {"shld": 99}}, []),
        (12.2, restored, []),
        (15.3, restored, ["shields_restored"]),
        (20, restored, []),
    ]:
        message = to_message({"vehicle": {"state": {"name": "Cutter", **sample}}})
        assert ids(handler.update(to_dict(message), t)) == expected, t


def _powering(powerplants: bool, engines: bool) -> dict:
    """A ship with the given power groups on. A false flag is left out, as the game does; `sensors` keeps the
    power block in the frame."""
    power = {"sensors": True} | ({"powerplants": True} if powerplants else {}) | ({"engines": True} if engines else {})
    return {"vehicle": {"state": {"name": "ANVL_Terrapin_Medic_1", "class_name": "ANVL_Terrapin_Medic", "power": power}}}


def _replayed(steps: list[tuple[float, dict]], step_s: float = 0.25) -> list[str]:
    """The events of a run that holds each frame until the next one's time."""
    handler, fired = Handler(), []
    for (t, frame), (until, _) in itertools.pairwise(steps):
        while t < until:
            fired += ids(handler.update(frame, t))
            t += step_s
    return fired


def test_engines_starting_after_the_powerplant_are_not_offline():
    # Recorded start-up (2026-12-19): the engines came on 1.65 s after the powerplant.
    fired = _replayed([(0.0, _powering(False, False)), (3.0, _powering(True, False)), (4.65, _powering(True, True)),
                       (20.0, {})])
    assert "engines_offline" not in fired and "powerplant_online" in fired


def test_engines_that_stay_off_or_go_off_are_reported():
    never_started = _replayed([(0.0, _powering(False, False)), (3.0, _powering(True, False)), (20.0, {})])
    assert never_started.count("engines_offline") == 1
    switched_off = _replayed([(0.0, _powering(True, True)), (10.0, _powering(True, False)), (12.0, _powering(True, True)),
                              (14.0, {})])
    assert switched_off.count("engines_offline") == 1


def _shielded(level: float | None, generators: bool, light: str) -> dict:
    """A powered ship with the newer shield readout. A false flag and a level of 0 are left out, as the game does."""
    power = {"powerplants": True, "engines": True} | ({"shield_generators": True} if generators else {})
    return {"vehicle": {"state": {
        "name": "AEGS_Avenger_Titan_1", "class_name": "AEGS_Avenger_Titan", "power": power,
        "shields": {} if level is None else {"level": level, "faces": [level]},
        "annunciators": {"shld": f"ANNUNCIATOR_STATE_{light}"}}}}


def test_shields_switched_off_are_not_reported_low_or_down():
    """Switching to NAV mode or cutting power turns the generators off and the level drains to nothing
    (PTU capture, 2026-12-18): nobody shot them down. Coming back up from empty is no "low" either."""
    handler = Handler()
    fired = ids(handler.update(_shielded(1.0, True, "NOMINAL"), 0.0))
    t = 1.0
    for level in (0.8, 0.5, 0.24, 0.1, None, None):
        fired += ids(handler.update(_shielded(level, False, "OFF"), t))
        t += 0.5
    # Power is back: the generators run, the level is still empty and the light shows MAJOR until it charges.
    for level in (None, None, 0.01, 0.2, 0.6, 0.95):
        fired += ids(handler.update(_shielded(level, True, "MAJOR_ON" if level is None else "NOMINAL"), t))
        t += 0.5
    assert fired == []


def test_shields_shot_down_with_the_generators_running_are_still_reported():
    handler = Handler()
    fired = ids(handler.update(_shielded(1.0, True, "NOMINAL"), 0.0))
    fired += ids(handler.update(_shielded(0.2, True, "NOMINAL"), 1.0))
    fired += ids(handler.update(_shielded(None, True, "MAJOR_ON"), 2.0))
    fired += ids(handler.update(_shielded(0.3, True, "NOMINAL"), 9.0))
    assert fired == ["shields_low", "shields_down", "shields_restored"]


def test_a_quantum_jump_is_not_an_arrival_in_the_star_system():
    """In the jump the game names only the star system as the place and drops the jurisdiction."""
    def frame(places: list[str], travel: str, jurisdiction: str | None) -> dict:
        location = {"hierarchy": [{"display_name": place} for place in places]}
        if jurisdiction:
            location["jurisdiction"] = {"display_name": jurisdiction}
        return {"actor": {"state": {"location": location}},
                "vehicle": {"state": {"name": "Cutter", "quantum_travel": {"state": f"QUANTUM_TRAVEL_STATE_{travel}"}}}}

    handler = Handler()
    fired = []
    for t, places, travel, law in [
        (0, ["Nyx System", "Levski"], "IDLE", "People's Alliance"),
        (1, ["Nyx System"], "TRAVELING", "Ungoverned"),
        (2, ["Nyx System"], "TRAVELING", "Ungoverned"),
        (3, ["Nyx System", "Keeger Belt"], "IDLE", "Ungoverned"),
    ]:
        fired += ids(handler.update(frame(places, travel, law), t))
    assert fired == ["jurisdiction_changed", "jump_started", "location_changed", "jump_finished"]


def test_engines_switched_on_a_few_seconds_after_the_powerplant_are_not_offline():
    # Recorded power-ups (2026-12-20): the engines came on 6.0, 7.0 and 6.7 s after the powerplant.
    fired = _replayed([(0.0, _powering(False, False)), (3.0, _powering(True, False)), (10.0, _powering(True, True)),
                       (25.0, {})])
    assert "engines_offline" not in fired


def _jumping(travel: str, eta: float | None = None) -> dict:
    """A ship's quantum drive; an ETA of 0 is left out, as the game does."""
    drive = {"state": f"QUANTUM_TRAVEL_STATE_{travel}"} | ({"eta_seconds": eta} if eta else {})
    return {"vehicle": {"state": {"name": "ANVL_Hornet_F7CM_Mk2_1", "quantum_travel": drive}}}


def test_a_jump_cut_short_is_not_an_arrival():
    """Recorded 2026-12-20: the pilot dropped out with 407 s to go and was told they had arrived. A real arrival
    ends with the ETA at nothing."""
    def last_event(etas: list[float | None]) -> object:
        handler = Handler()
        handler.update(_jumping("IDLE"), 0.0)
        fired = [handler.update(_jumping("TRAVELING", eta), t) for t, eta in enumerate(etas, 1)]
        return handler.update(_jumping("IDLE"), len(fired) + 1)[-1]

    cut_short, arrived = last_event([426.0, 415.0, 407.0]), last_event([3.0, 0.02, None])
    assert cut_short.type == arrived.type == "jump_finished"
    assert cut_short.data.get("aborted") is True and not arrived.data.get("aborted")


def test_a_respawn_somewhere_else_is_a_change_of_place():
    """Recorded 2026-12-20: for a moment a respawn sends no player at all, then the new place, and the jurisdiction
    a frame later. That used to pass for a fresh start, so neither change was reported."""
    def frame(place: str | None, jurisdiction: str | None = None) -> dict:
        game = {"game": {"state": "GAME_STATE_IN_GAME"}}
        if place is None:
            return game
        location = {"hierarchy": [{"display_name": place}]}
        if jurisdiction:
            location["jurisdiction"] = {"display_name": jurisdiction}
        return game | {"actor": {"state": {"location": location}}}

    handler, fired = Handler(), []
    for t, step in enumerate([frame("Nyx", "Ungoverned"), frame(None), frame("Station Alpha"),
                              frame("Station Alpha", "People's Alliance")]):
        fired += ids(handler.update(step, t))
    assert fired == ["location_changed", "jurisdiction_changed"]
    # Back in the menu there is no player and no game world: the next session starts fresh.
    handler.update({"game": {"state": "GAME_STATE_FRONT_END"}}, 10)
    assert handler.update(frame("Levski", "People's Alliance"), 11) == []


def test_health_is_read_as_the_game_shows_it_when_an_injury_lowers_the_maximum():
    # Recorded 2026-12-20: 51.8 of a maximum of 95.16 after an arm injury, and the game's own gauge said 51%.
    player = normalize({"actor": {"vitals": {"health": {"current": 51.8, "max": 95.16}}}})["player"]
    assert round(player["health_fraction"] * 100) == 52
    assert normalize({"actor": {"vitals": {"health": {"current": 100.0, "max": 100.0}}}})["player"]["health_fraction"] == 1.0


def test_a_weapons_warning_with_the_weapons_powered_is_not_reported_as_no_power():
    """Recorded 2026-12-20: the WPN light went to MAJOR in a fight while the weapons kept their power and five of
    six guns stayed ready, and the report said the weapons had no power."""
    def armed(powered: bool, light: str) -> dict:
        power = {"powerplants": True, "engines": True} | ({"weapons": True} if powered else {})
        return {"vehicle": {"state": {"name": "ANVL_Hornet_F7CM_Mk2_1", "power": power,
                                      "annunciators": {"wpn": f"ANNUNCIATOR_STATE_{light}"}}}}

    still_powered = _replayed([(0.0, armed(True, "NOMINAL")), (2.0, armed(True, "MAJOR_ON")), (6.0, {})])
    assert "weapons_unavailable" not in still_powered
    cut = _replayed([(0.0, armed(True, "NOMINAL")), (2.0, armed(False, "MAJOR_ON")), (6.0, {})])
    assert cut.count("weapons_unavailable") == 1


def test_a_pilot_who_is_down_is_not_told_the_air_is_not_breathable():
    # Recorded 2026-12-20: the ship was destroyed, and a second after "down" came "the air is not breathable".
    def pilot(health: float, breathable: bool) -> dict:
        vitals = {"health": {"max": 100.0} | ({"current": health} if health else {})}
        return {"actor": {"vitals": vitals, "environment": {"breathable_atmosphere": True} if breathable else {}}}

    fired = _replayed([(0.0, pilot(100.0, True)), (2.0, pilot(0.0, False)), (8.0, {})])
    assert fired == ["player_died"]
    assert _replayed([(0.0, pilot(100.0, True)), (2.0, pilot(80.0, False)), (8.0, {})]) == ["not_breathable"]


def test_a_hover_bike_has_no_landing_gear_to_report():
    """A hover bike works its gear by itself with its height above the ground (recorded 2026-12-20 on a Dragonfly:
    18 gear events in ten minutes, four of them in 1.8 s while hovering)."""
    def craft(kind: str, gear: str) -> dict:
        return {"vehicle": {"state": {"name": "DRAK_Dragonfly_1", "type": f"VEHICLE_TYPE_{kind}", "flight": {
            "state": {"gear": f"VEHICLE_COMPONENT_DEPLOYMENT_STATE_{gear}"}}}}}

    def events_of(kind: str) -> list[str]:
        return _replayed([(0.0, craft(kind, "DEPLOYED")), (2.0, craft(kind, "RETRACTED")),
                          (4.0, craft(kind, "DEPLOYED")), (6.0, {})])

    assert events_of("GRAVLEV") == []
    assert events_of("SPACESHIP") == ["gear_retracted", "gear_deployed"]


def test_a_hover_bike_neither_lands_nor_takes_off():
    """A hover bike sets down on every stop: five rides gave eight landings and take-offs (recorded 2026-12-20)."""
    def craft(kind: str, landed: bool) -> dict:
        return {"vehicle": {"state": {"name": "DRAK_Dragonfly_1", "type": f"VEHICLE_TYPE_{kind}",
                                      "flight": {"state": {"is_landed": landed}}}}}

    def events_of(kind: str) -> list[str]:
        return _replayed([(0.0, craft(kind, True)), (3.0, craft(kind, False)), (8.0, craft(kind, True)),
                          (12.0, {})])

    assert events_of("GRAVLEV") == []
    assert events_of("SPACESHIP") == ["took_off", "landed"]


def _set_down(*changes: tuple[float, bool], until: float) -> list[tuple[str, float]]:
    """The events of a flying ship whose `is_landed` changes at these times, ten frames a second, with the time."""
    handler, fired = Handler(), []
    for tick in range(round(until * 10) + 1):
        t = tick / 10
        landed = next((value for at, value in reversed(changes) if t >= at), False)
        frame = {"vehicle": {"state": {"name": "DRAK_Cutter_1", "type": "VEHICLE_TYPE_SPACESHIP",
                                       "flight": {"state": {"is_landed": landed}}}}}
        fired += [(event.type, t) for event in handler.update(frame, t)]
    return fired


def test_a_ship_that_tips_while_it_settles_has_not_taken_off():
    """On a rock: "Landing complete", and seconds later "airborne", with the ship still on the ground."""
    assert _set_down((5, True), (8, False), (10.5, True), (14, False), (18, True), until=60) == [("landed", 6.0)]


def test_a_touchdown_as_recorded_and_the_take_off_right_after_it():
    """The game's own flags of a touchdown on 2026-12-20: down for 0.2 s, up for 0.2 s, down for 10.9 s, and off."""
    assert _set_down((5, True), (5.2, False), (5.4, True), (16.3, False), until=60) == [
        ("landed", 6.4), ("took_off", 21.3)]


def test_a_ship_that_has_settled_takes_off_as_before():
    assert _set_down((5, True), (40, False), until=60) == [("landed", 6.0), ("took_off", 41.0)]


def test_downed_then_the_games_dead_event_is_a_death():
    def pilot(events=()) -> dict:
        frame = {"actor": {"vitals": {"health": {"max": 100.0}}}}
        if events:
            frame["events"] = {"events": [{"type": f"GAME_EVENT_TYPE_{event}"} for event in events]}
        return frame

    handler = Handler()
    handler.update({"actor": {"vitals": {"health": {"current": 100.0, "max": 100.0}}}}, 0.0)
    handler.mark_downed(1.0)
    fired = [event.type for t in (1.0, 5.0) for event in handler.update(pilot(), t)]
    fired += [event.type for event in handler.update(pilot(("ACTOR_DEAD",)), 20.0)]
    assert fired == ["player_down", "player_died"]
    assert handler.state["derived"]["player_dead"]
