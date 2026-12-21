"""Which mode and situation fit what the player is doing. These are recordings of the live game, so the detection has
to work on what the game really sends."""

from services.sc_telemetry import live, situation
from tests.star_citizen.telemetry import load_frames


def changes(values: list) -> list:
    return [value for index, value in enumerate(values) if index == 0 or value != values[index - 1]]


def follow(name: str) -> list[tuple[float, situation.Situation]]:
    tracker = situation.SituationTracker()
    return [(t, situation.Situation(**vars(tracker.update(frame, t)))) for t, frame in load_frames(name)]


def modes(name: str) -> list[str]:
    return changes([state.mode for _, state in follow(name)])


def situations(name: str) -> set:
    return {state.situation for _, state in follow(name)}


def test_on_foot_and_in_eva_the_mode_is_on_foot_and_eva_an_activity():
    assert modes("sprint_2026-10-27.jsonl") == ["on_foot"]
    assert modes("eva_door_2026-10-27.jsonl") == ["ship", "on_foot"]
    assert situations("eva_door_2026-10-27.jsonl") == {None}
    tracker = situation.SituationTracker()
    activities = {tracker.activity(frame) for t, frame in load_frames("eva_door_2026-10-27.jsonl")
                  if tracker.update(frame, t).mode == "on_foot"}
    assert "eva" in activities


def test_a_rover_shows_the_ground_vehicle_mode_once_the_player_sits_in_it():
    assert modes("ursa_2026-10-28.jsonl") == ["on_foot", "ground_vehicle"]  # walks up, then drives


def test_a_real_round_stays_in_the_ship_while_the_game_still_lists_the_seat():
    # Build 5.0.205: the vehicle arrives 7.5 s after sitting down and is gone 7 s before standing up.
    name = "terrapin_round_2026-12-19.jsonl"
    assert modes(name) == ["on_foot", "ship", "on_foot"]
    seat_without_ship = [state.mode for (_, state), (_, frame) in zip(follow(name), load_frames(name))
                         if frame["actor"]["state"].get("locomotion", "").endswith("SEATED") and "vehicle" not in frame]
    assert changes(seat_without_ship) == ["on_foot", "ship"]  # boarding: still on foot; leaving: still the ship


def test_a_round_with_take_off_quantum_and_landing_shows_those_situations_and_no_fight():
    # Build 5.0.205 with video: board, take off, NAV, two jumps, a decoy fired, land, power down, stand up.
    name = "terrapin_quantum_2026-12-19.jsonl"
    assert modes(name) == ["on_foot", "ship", "on_foot"]
    seen = changes([state.situation for _, state in follow(name) if state.mode == "ship"])
    assert "combat" not in seen  # the game says COMBAT for any ship in SCM
    assert seen.index("landing") < seen.index("quantum") < len(seen) - 1 - seen[::-1].index("landing")


def test_incoming_fire_or_a_weapons_lock_is_combat_and_stays_combat_for_a_while():
    states = follow("combat_2026-10-28.jsonl")

    def lit(frame: dict, *names: str) -> bool:
        lights = frame.get("vehicle", {}).get("state", {}).get("annunciators", {})
        return any("MAJOR" in lights.get(name, "") for name in names)

    signs = [t for t, frame in load_frames("combat_2026-10-28.jsonl") if lit(frame, "hit", "misl", "radr")]
    hits = [t for t, frame in load_frames("combat_2026-10-28.jsonl") if lit(frame, "hit")]
    assert next(t for t, state in states if state.situation == "combat") == signs[0]
    assert all(state.situation == "combat" for t, state in states if hits[0] <= t <= hits[-1])


def _ship(t_operator: list[tuple[float, str, str]]) -> list:
    tracker = situation.SituationTracker()
    out = []
    for t, operator, master in t_operator:
        frame = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED",
                                     "operator_mode": f"ACTOR_OPERATOR_MODE_{operator}"}},
                 "vehicle": {"state": {"type": "VEHICLE_TYPE_SPACESHIP",
                                       "master_mode": {"mode": f"VEHICLE_MASTER_MODE_{master}"}}}}
        out.append(tracker.update(frame, t).situation)
    return out


def test_the_missile_mode_passed_through_on_the_way_to_scm_is_no_fight():
    # NAV to SCM: QUANTUM_NAVIGATION, one frame of MISSILE, then COMBAT (recorded five times, December 2026).
    switch = [(0.0, "QUANTUM_NAVIGATION", "NAVIGATION"), (1.0, "MISSILE", "SCM"), (1.05, "MISSILE", "SCM"),
              (1.1, "COMBAT", "SCM"), (4.0, "COMBAT", "SCM")]
    assert _ship(switch) == ["quantum", None, None, None, None]
    armed = [(0.0, "COMBAT", "SCM"), (10.0, "MISSILE", "SCM"), (11.0, "MISSILE", "SCM"),
             (10.0 + situation.MISSILE_HOLD_SECONDS, "MISSILE", "SCM"), (14.0, "COMBAT", "SCM")]
    assert _ship(armed) == [None, None, None, "combat", "combat"]


def test_nav_reported_in_scm_is_no_quantum():
    # Shields overheated in SCM: the game reported QUANTUM_NAVIGATION with the master mode still SCM.
    assert _ship([(0.0, "QUANTUM_NAVIGATION", "SCM"), (1.0, "QUANTUM_NAVIGATION", "NAVIGATION")]) == [None, "quantum"]


def test_a_new_mode_must_hold_before_the_panel_follows():
    tracker = situation.SituationTracker()
    seated = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED"}},
              "vehicle": {"state": {"type": "VEHICLE_TYPE_SPACESHIP"}}}
    on_foot = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT"}}}
    assert tracker.update(seated, 0.0).mode == "ship"
    assert tracker.update(on_foot, 0.5).mode == "ship"
    assert tracker.update(seated, 0.8).mode == "ship"
    assert tracker.update(on_foot, 1.0).mode == "ship"
    assert tracker.update(on_foot, 1.0 + situation.SETTLE_SECONDS).mode == "on_foot"


def _walker(health: float, *, breathable: bool = True, oxygen: float = 1.0, events: tuple = ()) -> dict:
    frame = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT"},
                       "vitals": {"health": {"max": 100.0} | ({"current": health} if health else {}),
                                  "oxygen": {"max": 1.0} | ({"current": oxygen} if oxygen else {})},
                       "environment": {"external_temperature": 21.0 if breathable else -273.15}
                       | ({"breathable_atmosphere": True} if breathable else {})}}
    if events:
        frame["events"] = {"events": [{"type": f"GAME_EVENT_TYPE_{event}"} for event in events]}
    return frame


def test_on_foot_losing_health_is_a_fight_and_at_zero_dead_not_a_situation():
    tracker = situation.SituationTracker()
    assert tracker.update(_walker(100.0), 0.0).situation is None
    assert tracker.update(_walker(80.0), 1.0).situation == "combat"
    assert tracker.update(_walker(80.0), 10.0).situation == "combat"
    state = tracker.update(_walker(0.0), 12.0)
    assert (state.situation, state.life, tracker.activity(_walker(0.0))) == (None, "dead", "dead")
    state = tracker.update(_walker(100.0), 40.0)
    assert (state.situation, state.life) == (None, None)


def test_a_slow_drain_of_health_still_counts_as_a_loss():
    tracker = situation.SituationTracker()
    assert [tracker.update(_walker(100.0 - 0.2 * step), step / 20).situation for step in range(5)][-1] == "combat"


def test_health_lost_in_a_vacuum_is_suffocation_not_a_fight():
    # Recorded 2026-12-20: out on a ship's deck without a helmet, oxygen gone, 6 health a second.
    tracker = situation.SituationTracker()
    tracker.update(_walker(100.0, breathable=False, oxygen=0.0), 0.0)
    state = tracker.update(_walker(94.0, breathable=False, oxygen=0.0), 1.0)
    assert (state.situation, state.suffocating) == (None, True)
    assert tracker.activity(_walker(94.0, breathable=False, oxygen=0.0)) == "suffocating"
    state = tracker.update(_walker(93.0, oxygen=0.5), 2.0)  # helmet on, the air flickering back
    assert (state.situation, state.suffocating) == (None, True)
    assert tracker.update(_walker(93.0), 20.0).suffocating is False


def test_downed_only_when_the_game_log_says_so_and_dead_when_the_game_says_dead():
    tracker = situation.SituationTracker()
    tracker.update(_walker(100.0), 0.0)
    tracker.mark_downed(1.0)
    assert tracker.update(_walker(0.0), 2.0).life == "downed"
    assert tracker.update(_walker(0.0, events=("ACTOR_DEAD",)), 20.0).life == "dead"  # bled out
    assert tracker.update(_walker(100.0), 40.0).life is None
    late = situation.SituationTracker()
    late.update(_walker(0.0), 0.0)
    assert late.state.life == "dead"
    late.mark_downed(2.0)  # the log line came a moment after the health
    assert late.state.life == "downed"


def _seated(seat: str, role: str, **vehicle) -> dict:
    return {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED", "seat_name": seat,
                                "crew_role": f"ACTOR_CREW_ROLE_{role}"}},
            **({"vehicle": {"state": {"type": "VEHICLE_TYPE_SPACESHIP", **vehicle}}} if vehicle is not None else {})}


def test_a_gunner_seat_or_a_remote_turret_is_the_turret_mode():
    # Seat names as the game sends them (a Liberator's top turret, a Hornet's pilot seat), with made-up ids.
    assert situation.detect_mode(_seated("ANVL_Liberator_Turret_Top_1", "GUNNER", name="ANVL_Liberator_1")) == "turret"
    turret_seat = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED",
                                       "seat_name": "ANVL_Liberator_Turret_Top_1"}}}
    assert situation.detect_mode(turret_seat) == "turret"  # before the ship is described
    remote = _seated("ANVL_Hornet_F7CM_Mk2_Seat_Pilot_1", "CREW", name="ANVL_Hornet_1")
    assert situation.detect_mode(remote) == "turret"
    assert situation.activity(remote, situation.Situation("turret")) == "remote_turret"
    assert situation.detect_mode(_seated("ANVL_Hornet_F7CM_Mk2_Seat_Pilot_1", "PILOT", name="ANVL_Hornet_1")) == "ship"
    assert situation.SITUATIONS["turret"] == ()


def test_every_panel_names_groups_the_live_view_has():
    groups = {group for group, _ in live.GROUPS}
    for panel in situation.panels():
        assert panel["groups"] and {slot["group"] for slot in panel["groups"]} <= groups
        assert {slot["size"] for slot in panel["groups"]} <= {"regular", "compact"}
        assert panel["situation"] is None or panel["situation"] in situation.SITUATIONS[panel["mode"]]


def test_the_activity_names_what_the_player_does_finer_than_mode_and_situation():
    from services.sc_telemetry.situation import Situation, activity

    ship = lambda **state: {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED"}},
                            "vehicle": {"state": {"power": {"engines": True}, **state}}}

    def walker(temperature=21.0, pressure=1.0, breathable=True, heart=60.0, health_max=100.0, gravity=1.0):
        return {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT"},
                          "vitals": {"pressure": pressure, "gravity": gravity, "heart_rate": heart,
                                     "health": {"current": 50.0, "max": health_max}},
                          "environment": {"external_temperature": temperature}
                          | ({"breathable_atmosphere": True} if breathable else {})}}

    on_foot = Situation("on_foot")
    assert activity({"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_EVA"}}}, on_foot) == "eva"
    assert activity({"actor": {}}, Situation("on_foot", life="downed")) == "downed"
    assert activity(walker(), on_foot) == "indoors"
    assert activity(walker(temperature=32.0, pressure=1.05), on_foot) == "outdoors"
    assert activity(walker(temperature=-273.15, pressure=0.0, breathable=False), on_foot) == "vacuum_with_gravity"
    assert activity(walker(heart=150.0), on_foot) == "out_of_breath"
    assert activity(walker(health_max=95.2), on_foot) == "injured"
    entry = ship(flight={"instruments": {"altitude": 40000.0, "radar_altitude": 40000.0,
                                         "vertical_speed_indicator": -400.0, "speed": 600.0}})
    assert activity(entry, Situation("ship", "quantum")) == "atmospheric_entry"
    hangar = ship(flight={"state": {"is_landed": True}, "instruments": {"atmospheric_density": 1.2}})
    assert activity(hangar, Situation("ship")) == "in_hangar"
    assert activity(ship(annunciators={"radr": "ANNUNCIATOR_STATE_MAJOR_ON"}),
                    Situation("ship", "combat")) == "weapons_lock"
    assert activity(ship(power={"engines": False, "shields": False}), Situation("ship", None)) == "powered_down"
    assert activity(ship(quantum_travel={"state": "QUANTUM_TRAVEL_STATE_TRAVELING"}),
                    Situation("ship", "quantum")) == "quantum_travel"
    assert activity(ship(flight={"state": {"is_landed": True}}), Situation("ship", None)) == "landed"
    assert activity(ship(annunciators={"misl": "ANNUNCIATOR_STATE_MAJOR_FLASHING"}),
                    Situation("ship", "combat")) == "missile_inbound"
    assert activity(ship(flight={"instruments": {"speed": 200.0}}), Situation("ship", None)) == "flying"
    assert activity({}, Situation()) is None


def test_a_hover_bike_is_a_ground_vehicle_riding_or_parked():
    from services.sc_telemetry.situation import SituationTracker

    def bike(speed: float) -> dict:
        return {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED"}},
                "vehicle": {"state": {"type": "VEHICLE_TYPE_GRAVLEV", "power": {"engines": True},
                                      "flight": {"state": {"is_landed": False,
                                                           "gear": "VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYING"},
                                                 "instruments": {"speed": speed}}}}}

    tracker = SituationTracker()
    state = tracker.update(bike(20.0), 0.0)
    assert state.mode == "ground_vehicle" and state.situation is None
    assert tracker.activity(bike(20.0)) == "riding" and tracker.activity(bike(0.2)) == "parked"
