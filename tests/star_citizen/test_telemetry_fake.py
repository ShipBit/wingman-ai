"""scripts/sc_telemetry_fake.py plays Star Citizen situations for testing without the game. Each one has to look like
that situation in the game, so a view can be designed and checked against it."""

from services.sc_telemetry import live
from tests.star_citizen.telemetry import ids, leaf_paths, recorded_paths, replay, to_message

DELAY = 2.0
SHIP_GROUPS = {"flight", "altitude", "fuel", "defense", "systems", "power", "quantum", "weapons", "assists",
               "vehicle"}


def play(script, scenario: str, live_only: bool = False) -> list[dict]:
    return [frame for _, frame in script.frames(DELAY, scenario=scenario, live=live_only)]


def groups(frame: dict) -> set[str]:
    return {group["id"] for group in live.view(frame)}


def changes(values: list) -> list:
    """The values in order, each run of repeats as one."""
    return [value for index, value in enumerate(values) if index == 0 or value != values[index - 1]]


def test_every_frame_is_a_message_the_game_could_send(fake_script):
    for scenario in fake_script.SCENARIOS:
        for live_only in (False, True):
            for frame in play(fake_script, scenario, live_only)[::40]:
                to_message(frame)


def test_on_foot_and_in_eva_there_is_no_ship(fake_script):
    for scenario in ("on-foot", "eva"):
        for frame in play(fake_script, scenario):
            assert "vehicle" not in frame and "weapons" not in frame
            assert not groups(frame) & SHIP_GROUPS
    eva = [frame for frame in play(fake_script, "eva")
           if frame["actor"]["state"]["locomotion"] == "ACTOR_LOCOMOTION_STATE_EVA"]
    assert eva
    assert all(frame["actor"]["vitals"]["gravity"] == 0 for frame in eva)
    assert not any(frame["actor"]["environment"]["breathable_atmosphere"] for frame in eva)
    assert eva[-1]["actor"]["vitals"]["oxygen"]["current"] < eva[0]["actor"]["vitals"]["oxygen"]["current"]


def test_a_quantum_jump_spools_calibrates_travels_and_cools_down_as_in_the_game(fake_script):
    frames = play(fake_script, "transit")
    travel = [frame["vehicle"]["state"]["quantum_travel"] for frame in frames]
    states = changes([leg["state"].removeprefix("QUANTUM_TRAVEL_STATE_") for leg in travel])
    # The game reports IDLE while spooling and calibrating; it never sent ALIGNING.
    assert states[states.index("TRAVELING") - 1:] == ["IDLE", "TRAVELING", "COOLDOWN", "IDLE"]
    before = [leg for leg in travel[:next(i for i, leg in enumerate(travel) if leg["state"].endswith("TRAVELING"))]]
    assert before[-1]["spool_ratio"] == 1.0 and before[-1]["calibration_ratio"] > 0.95
    jump = [leg for leg in travel if leg["state"] == "QUANTUM_TRAVEL_STATE_TRAVELING"]
    seconds = len(jump) / fake_script.FRAMES_PER_SECOND
    assert 60 <= seconds <= 90
    assert abs(jump[0]["eta_seconds"] - seconds) < 1.5
    distances = [leg["remaining_distance_m"] for leg in jump]
    assert distances == sorted(distances, reverse=True) and distances[0] > 1e9
    assert all("remaining_distance_m" not in leg for leg in travel if not leg["state"].endswith("TRAVELING"))
    modes = {frame["actor"]["state"]["operator_mode"] for frame in frames if
             frame["vehicle"]["state"]["quantum_travel"]["state"] == "QUANTUM_TRAVEL_STATE_TRAVELING"}
    assert modes == {"ACTOR_OPERATOR_MODE_QUANTUM_NAVIGATION"}
    assert "quantum" in groups(frames[len(frames) // 2])


def test_combat_wears_the_shield_faces_down_and_uses_countermeasures(fake_script):
    frames = play(fake_script, "combat")
    ship = [frame["vehicle"]["state"] for frame in frames]
    assert "ACTOR_OPERATOR_MODE_COMBAT" in {frame["actor"]["state"]["operator_mode"] for frame in frames}
    faces = [state["shields"]["faces"] for state in ship]
    down = next(index for index, face in enumerate(faces) if not any(face))
    assert any(min(face) > 0.5 for face in faces[down:])  # they regenerate
    assert any(face[0] != face[1] for face in faces)  # unevenly
    assert ship[-1]["health"] < ship[0]["health"]
    for light in ("hit", "misl", "radr"):
        assert any(state["annunciators"][light] != "ANNUNCIATOR_STATE_NOMINAL" for state in ship), light
    decoys = [frame["weapons"]["countermeasures"][0]["amount"] for frame in frames]
    assert decoys[-1] < decoys[0]
    fields = {field["id"] for group in live.view(frames[0]) for field in group["fields"]}
    assert {"shield_front", "shield_back"} <= fields


def test_flight_takes_off_within_scm_speeds(fake_script):
    frames = play(fake_script, "flight")
    instruments = [frame["vehicle"]["state"]["flight"]["instruments"] for frame in frames]
    assert max(item["speed"] for item in instruments) <= 225
    gear = changes([frame["vehicle"]["state"]["flight"]["state"]["gear"][35:] for frame in frames])
    assert gear == ["DEPLOYED", "RETRACTED", "DEPLOYED"]
    assert all(item["radar_altitude"] <= item["altitude"] for item in instruments)


def test_live_frames_carry_only_what_the_game_was_seen_sending(fake_script):
    recorded = recorded_paths()
    assert fake_script.LIVE_PATHS == recorded
    for scenario in fake_script.SCENARIOS:
        for frame in play(fake_script, scenario, live_only=True)[::25]:
            assert leaf_paths(frame) <= recorded, scenario


def test_a_live_quantum_jump_shows_as_the_game_shows_it(fake_script):
    """Without quantum travel fields, the thruster light and zero g are the jump, as in the game."""
    frames = fake_script.frames(DELAY, start=1_000_000.0, scenario="transit", live=True)
    found = ids(replay(frames)[1])
    assert found.index("jump_started") < found.index("jump_finished")


def test_the_demo_is_a_pilots_round_that_loops_without_a_jump(fake_script):
    frames = play(fake_script, "demo")
    def locomotion(frame):
        return frame["actor"]["state"]["locomotion"].removeprefix("ACTOR_LOCOMOTION_STATE_")
    assert changes([locomotion(frame) for frame in frames]) == ["ON_FOOT", "SEATED", "ON_FOOT"]
    # As in the real round: seated a while before the ship shows up and after it is gone.
    seated = [frame for frame in frames if locomotion(frame) == "SEATED"]
    assert changes(["vehicle" in frame for frame in seated]) == [False, True, False]
    ship = [frame["vehicle"]["state"] for frame in seated if "vehicle" in frame]
    # A cold start as recorded: nothing on when the ship appears, the systems first, the engines after them.
    assert not any(ship[0]["power"].values())
    first_on = {}
    for index, state in enumerate(ship):
        for name, on in state["power"].items():
            if on:
                first_on.setdefault(name, index)
    assert max(first_on, key=first_on.get) == "engines"
    lamps = changes([state["annunciators"]["shld"].rsplit("_STATE_", 1)[-1] for state in ship])
    assert lamps[:4] == ["OFF", "MAJOR_ON", "MINOR_ON", "NOMINAL"]  # "Shields down" while they charge
    gear = changes([state["flight"]["state"]["gear"].rsplit("_", 1)[-1] for state in ship])
    assert gear == ["DEPLOYED", "RETRACTING", "RETRACTED", "DEPLOYING", "DEPLOYED"]
    modes = {frame["actor"]["state"]["operator_mode"] for frame in seated if "vehicle" in frame}
    assert modes == {"ACTOR_OPERATOR_MODE_COMBAT", "ACTOR_OPERATOR_MODE_QUANTUM_NAVIGATION"}
    nav = [state for state in ship if state["master_mode"]["mode"].endswith("NAVIGATION")]
    assert nav and not any(state["power"]["shield_generators"] for state in nav)
    assert changes([state["flight"]["state"]["is_landed"] for state in ship]) == [True, False, True]
    assert max(state["flight"]["instruments"]["speed"] for state in ship) <= 220
    assert len(frames) / fake_script.FRAMES_PER_SECOND >= 180  # slow enough to read the instruments
    assert locomotion(frames[0]) == locomotion(frames[-1])
    assert abs(frames[0]["actor"]["vitals"]["heart_rate"] - frames[-1]["actor"]["vitals"]["heart_rate"]) < 5
