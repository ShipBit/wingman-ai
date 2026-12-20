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


def test_on_foot_and_in_eva_the_mode_is_on_foot_and_eva_its_situation():
    assert modes("sprint_2026-10-27.jsonl") == ["on_foot"]
    assert modes("eva_door_2026-10-27.jsonl") == ["ship", "on_foot"]
    assert "eva" in situations("eva_door_2026-10-27.jsonl")


def test_a_rover_shows_the_ship_mode_once_the_player_sits_in_it():
    assert modes("ursa_2026-10-28.jsonl") == ["on_foot", "ship"]  # walks up, then drives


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


def test_incoming_fire_is_combat_and_stays_combat_for_a_while():
    states = follow("combat_2026-10-28.jsonl")
    hits = [t for t, frame in load_frames("combat_2026-10-28.jsonl")
            if "MAJOR" in frame.get("vehicle", {}).get("state", {}).get("annunciators", {}).get("hit", "")]
    assert next(t for t, state in states if state.situation == "combat") == hits[0]
    assert all(state.situation == "combat" for t, state in states if hits[0] <= t <= hits[-1])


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


def test_on_foot_losing_health_is_a_fight_and_at_zero_downed():
    tracker = situation.SituationTracker()

    def frame(health):
        return {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT"},
                          "vitals": {"health": {"current": health, "max": 100.0}}}}

    assert tracker.update(frame(100.0), 0.0).situation is None
    assert tracker.update(frame(80.0), 1.0).situation == "combat"
    assert tracker.update(frame(80.0), 10.0).situation == "combat"
    assert tracker.update(frame(0.0), 12.0).situation == "downed"
    assert tracker.update(frame(100.0), 40.0).situation is None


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
    assert activity({"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_EVA"}}},
                    Situation("on_foot", "eva")) == "eva"
    assert activity({"actor": {}}, Situation("on_foot", "downed")) == "downed"
    assert activity(ship(power={"engines": False, "shields": False}), Situation("ship", None)) == "powered_down"
    assert activity(ship(quantum_travel={"state": "QUANTUM_TRAVEL_STATE_TRAVELING"}),
                    Situation("ship", "quantum")) == "quantum_travel"
    assert activity(ship(flight={"state": {"is_landed": True}}), Situation("ship", None)) == "landed"
    assert activity(ship(annunciators={"misl": "ANNUNCIATOR_STATE_MAJOR_FLASHING"}),
                    Situation("ship", "combat")) == "missile_inbound"
    assert activity(ship(flight={"instruments": {"speed": 200.0}}), Situation("ship", None)) == "flying"
    assert activity({}, Situation()) is None


def test_a_hover_bike_working_its_own_gear_is_not_landing():
    from services.sc_telemetry.situation import Situation, SituationTracker, activity

    frame = {"actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED"}},
             "vehicle": {"state": {"type": "VEHICLE_TYPE_GRAVLEV", "power": {"engines": True},
                                   "flight": {"state": {"is_landed": False, "gear": "VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYING"},
                                              "instruments": {"speed": 20.0}}}}}
    tracker = SituationTracker()
    state = tracker.update(frame, 0.0)
    assert state.mode == "ship" and state.situation is None
    assert activity(frame, Situation(state.mode, state.situation)) == "flying"
