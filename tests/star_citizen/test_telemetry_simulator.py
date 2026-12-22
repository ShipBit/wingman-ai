"""The dev-mode simulator: a developer plays scenarios into Core, jumps to their beats and pins values by hand."""

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.enums import ScTelemetryState

from services.sc_telemetry.simulator_control import SimulatedReader, Simulator, SimulatorController, scenarios
from tests.support import REPO_ROOT


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def beat_named(scenario: str, label: str) -> int:
    beats = next(s for s in scenarios() if s["id"] == scenario)["beats"]
    return next(b["index"] for b in beats if b["label"] == label)


def test_a_jump_loads_the_beats_state_at_once_and_plays_on_from_there():
    clock = Clock()
    simulator = Simulator("demo", clock=clock)
    takeoff = beat_named("demo", "Gear up, climbing out")

    simulator.jump(takeoff)

    state = simulator.state()
    assert state["gear"] == "RETRACTED" and state["altitude"] == 1200.0 and state["locomotion"] == "seated"
    assert simulator.status()["beat"] == takeoff and simulator.status()["progress"] == 1.0
    clock.now += 13  # longer than the beat: the next one glides on
    assert simulator.status()["beat"] == takeoff + 1
    assert 1200.0 < simulator.state()["altitude"] < 2600.0


def test_a_repeated_beat_plays_over_and_over_until_released():
    clock = Clock()
    simulator = Simulator("demo", clock=clock)
    beat = 5
    simulator.update(repeat=beat)
    assert simulator.status()["beat"] == beat and simulator.status()["repeat"] == beat
    span = simulator._line.spans[beat][1]
    for _ in range(4):
        clock.now += span * 0.6
        assert simulator.status()["beat"] == beat
    simulator.update(repeat=-1)
    assert simulator.status()["repeat"] is None
    clock.now += span
    assert simulator.status()["beat"] > beat  # played on into the next beats


def test_jumping_elsewhere_or_loading_a_scenario_ends_the_repeat():
    simulator = Simulator("demo", clock=Clock())
    simulator.update(repeat=3)
    simulator.update(beat=3)
    assert simulator.status()["repeat"] == 3
    simulator.update(beat=6)
    assert simulator.status()["repeat"] is None
    simulator.update(repeat=2)
    simulator.update(scenario="transit")
    assert simulator.status()["repeat"] is None


def test_a_beat_that_does_not_exist_cannot_repeat():
    simulator = Simulator("demo", clock=Clock())
    with pytest.raises(ValueError):
        simulator.update(repeat=999)


def test_the_loop_wraps_and_without_it_the_scenario_stops_at_its_end():
    clock = Clock()
    simulator = Simulator("on-foot", clock=clock)
    duration = simulator.status()["duration"]
    clock.now += duration + 3
    assert simulator.status()["playing"] and simulator.status()["time"] == pytest.approx(3)

    simulator.update(loop=False)
    clock.now += duration
    status = simulator.status()
    assert not status["playing"] and status["time"] == pytest.approx(duration, abs=1e-3)


def test_the_simulated_reader_sends_frames_the_service_reads_like_the_games():
    simulator = Simulator("combat", clock=Clock())
    simulator.jump(beat_named("combat", "Missile inbound, decoys out, boost"))
    messages, states = [], []
    reader = SimulatedReader(simulator, messages.append, lambda state, detail: states.append(state), print)
    reader.start()
    try:
        asyncio.run(asyncio.sleep(0.3))
    finally:
        assert reader.stop()
    assert states[:2] == ["connected", "live"] and states[-1] == "stopped"
    assert messages and messages[-1].header.sequence == len(messages)
    last = messages[-1]
    lamp = last.vehicle.state.annunciators
    assert lamp.DESCRIPTOR.fields_by_name["misl"].enum_type.values_by_number[lamp.misl].name.endswith("FLASHING")
    assert last.game.state == 3  # in game, so the service reads it


def test_an_unchanged_frame_is_not_built_and_sent_again_on_every_tick():
    clock = Clock()
    simulator = Simulator("combat", clock=clock)
    simulator.update(playing=False)
    messages = []
    reader = SimulatedReader(simulator, messages.append, lambda state, detail: None, print)
    reader.start()
    try:
        asyncio.run(asyncio.sleep(0.45))
        paused = len(messages)
        simulator.update(playing=True)
        for _ in range(3):
            clock.now += 0.5
            asyncio.run(asyncio.sleep(0.15))
    finally:
        assert reader.stop()
    assert paused == 1  # a paused simulator sends its frame once, not on every tick
    assert len(messages) > paused and messages[-1].header.sequence == len(messages)


def test_the_simulator_is_there_without_dev_mode():
    from wingman_core import WingmanCore

    core = SimpleNamespace(settings_service=SimpleNamespace(settings=SimpleNamespace(debug_mode=False)))
    assert WingmanCore._sc_simulator(core) is not None


def test_the_service_reads_the_simulator_in_place_of_the_game_and_goes_back(telemetry):
    from services.sc_telemetry.simulator_control import SimulatorController
    from tests.star_citizen.gamelog import until

    controller = SimulatorController()
    controller.simulator.update(scenario="combat")

    async def run():
        await telemetry.simulate(controller)
        await until(lambda: telemetry.frame() is not None and telemetry.frames > 3)
        assert telemetry.status().vehicle and "Gladius" in telemetry.status().vehicle
        # Off in the settings stays off for the player, whatever the simulator plays.
        assert telemetry.status().state == ScTelemetryState.OFF
        await telemetry.simulate(None)  # telemetry is off in the settings: nothing reads after the simulator
        assert not telemetry.running and telemetry.frame() is None

    asyncio.run(run())


def test_skills_read_the_players_state_as_core_detects_it(telemetry):
    from services.sc_telemetry.simulator_control import SimulatorController
    from tests.star_citizen.gamelog import until
    from wingmen.facade import SkillScTelemetry

    controller = SimulatorController()
    controller.show("turret")
    facade = SkillScTelemetry()

    async def run():
        assert facade.situation() is None  # nothing comes yet
        await telemetry.simulate(controller)
        await until(lambda: (facade.situation() or {}).get("mode") == "turret")
        state = facade.situation()
        assert state["situation"] is None and state["activity"] == "weapons_lock"
        assert state["life"] is None and state["since"] <= state["activity_since"] <= time.time()
        state["mode"] = "ship"  # a copy
        assert facade.situation()["mode"] == "turret"
        await telemetry.simulate(None)

    asyncio.run(run())


def test_the_catalog_offers_every_built_scenario_and_names_its_recordings():
    from services.sc_telemetry.simulator import CATALOG, SCENARIOS
    from services.sc_telemetry.simulator_control import scenarios
    from tests.star_citizen.telemetry import FIXTURES
    import os

    recorded = {name[:-len(".jsonl.gz")] for name in os.listdir(FIXTURES)}
    from services.sc_telemetry.situation import MODES, SITUATIONS

    assert set(SCENARIOS) - {"tour"} <= {entry["id"] for entry in CATALOG}  # the tour is for tests and the CLI
    for entry in CATALOG:
        assert set(entry["recordings"]) <= recorded, entry["id"]
        assert entry["mode"] in MODES
        assert all(state is None or state in SITUATIONS[entry["mode"]] for state in entry["situations"])
    offered = {item["id"] for item in scenarios() if item["playable"]}
    assert offered == set(SCENARIOS) - {"tour"}
    assert all(item["beats"] for item in scenarios() if item["playable"])


def test_every_mode_and_situation_has_a_playable_beat_that_shows_it():
    from services.sc_telemetry.preview import states

    shown = {(beat["mode"], beat["situation"]): item["id"] for item in scenarios() if item["playable"]
             for beat in item["beats"]}
    assert set(states()) <= set(shown)
    for item in scenarios():
        entry_states = {(item["mode"], situation or None) for situation in item["situations"]}
        assert entry_states <= {(beat["mode"], beat["situation"]) for beat in item["beats"]}, item["id"]


def test_showing_a_mode_repeats_the_beat_that_shows_it():
    from services.sc_telemetry.preview import states
    from services.sc_telemetry.simulator_control import SimulatorController, target

    by_id = {item["id"]: item for item in scenarios()}
    for mode, situation in states():
        scenario, index = target(mode, situation)
        beat = by_id[scenario]["beats"][index]
        assert (beat["mode"], beat["situation"]) == (mode, situation)
    controller = SimulatorController()
    controller.show("turret")
    status = controller.simulator.status()
    assert (status["scenario"], status["repeat"], status["playing"]) == (*target("turret"), True)
    with pytest.raises(ValueError):
        controller.show("ship", "eva")


def test_the_simulator_carries_out_the_default_wingmens_game_actions():
    from services.sc_telemetry.simulator_control import ACTIONS, SimulatedReader, Simulator

    clock = [0.0]
    sim = Simulator("demo", clock=lambda: clock[0])
    sim.playing = False
    sim.jump(12)  # gear up, climbing out
    vehicle = lambda: sim.frame()["vehicle"]["state"]
    assert vehicle()["flight"]["state"]["gear"].endswith("RETRACTED")

    assert sim.act("v_toggle_landing_system") == "OK"
    assert vehicle()["flight"]["state"]["gear"].endswith("DEPLOYING")
    clock[0] += 3.4
    assert vehicle()["flight"]["state"]["gear"].endswith("DEPLOYED")

    assert sim.act("v_lights") == "OK" and vehicle()["lights_enabled"] is False
    assert sim.act("v_ifcs_vector_decoupling_toggle") == "OK"
    assert vehicle()["flight"]["settings"]["ifcs_coupled"]["active"] is False
    assert sim.act("v_power_toggle_shields") == "OK"
    assert not vehicle()["power"]["shield_generators"] and vehicle()["power"]["engines"]
    assert sim.act("v_power_toggle_shields") == "OK" and vehicle()["power"]["shield_generators"]
    # A command that names the state sets it, also twice in a row.
    for _ in range(2):
        assert sim.act("v_power_set_shields_off") == "OK" and not vehicle()["power"]["shield_emitters"]
    assert sim.act("v_power_set_shields_on") == "OK" and vehicle()["power"]["shield_emitters"]
    for _ in range(2):
        assert sim.act("v_lights_on") == "OK" and vehicle()["lights_enabled"] is True
    assert sim.act("v_no_such_action") == "UNKNOWN_ACTION"
    # It lists what the game lists, under the game's categories, so the command editor shows the same choice. An
    # action it has nothing to show for is accepted, as the game accepts some and does nothing.
    listed = {action.action_name: action.category for action in SimulatedReader.actions}
    assert set(ACTIONS) <= set(listed) and listed["emote_wave"] == "player_emotes"
    assert sim.act("emote_wave") == "OK"

    sim.jump(0)  # on foot: no ship to act on
    sim.overrides.clear()
    assert sim.act("v_toggle_landing_system") == "FILTERED"
    templates = (Path(REPO_ROOT) / "templates" / "configs" / "Star Citizen" / "Computer.template.yaml").read_text()
    # The Computer sends nothing the simulator does not list.
    assert {line.split("action_name:")[1].strip() for line in templates.splitlines() if "action_name:" in line} \
        <= set(listed)


def test_the_cockpit_preview_plays_the_simulator_without_feeding_the_game_s_telemetry():
    from services.sc_telemetry.simulator_control import SimulatorController

    controller = SimulatorController()
    first = controller.preview()
    second = controller.preview()
    assert not controller.active
    assert first["frame"]["actor"]["state"]["player_name"] and first["mode"] in ("on_foot", "ship")
    assert second["frames"] == first["frames"] + 1



def test_the_sequences_set_actions_set_a_state_whatever_it_was():
    from services.sc_telemetry.simulator_control import GEAR_SECONDS, Simulator

    clock = [0.0]
    sim = Simulator("demo", clock=lambda: clock[0])
    sim.update(beat=12, playing=False)  # flying, gear up, powered
    gear = lambda: sim.frame()["vehicle"]["state"]["flight"]["state"]["gear"]
    assert sim.act("v_retract_landing_system") == "OK" and gear().endswith("RETRACTED")
    assert sim.act("v_deploy_landing_system") == "OK" and gear().endswith("DEPLOYING")
    clock[0] += GEAR_SECONDS + 0.1
    assert sim.act("v_deploy_landing_system") == "OK" and gear().endswith("DEPLOYED")
    assert sim.act("v_power_set_thrusters_off") == "OK" and not sim.frame()["vehicle"]["state"]["power"]["engines"]
    assert sim.act("v_power_set_thrusters_off") == "OK" and not sim.frame()["vehicle"]["state"]["power"]["engines"]
    assert sim.act("v_power_set_thrusters_on") == "OK" and sim.frame()["vehicle"]["state"]["power"]["engines"]
    assert sim.act("v_power_set_off") == "OK" and sim.act("v_power_set_off") == "OK"
    assert not sim.frame()["vehicle"]["state"]["power"]["engines"]


def test_the_api_shows_a_mode_and_situation_on_request():
    from api.interface import ScSimulatorUpdate
    from services.sc_telemetry.simulator_control import SimulatorController, target
    from wingman_core import WingmanCore

    controller = SimulatorController()
    core = SimpleNamespace(_sc_simulator=lambda: controller)
    status = asyncio.run(WingmanCore.update_sc_simulator(core, ScSimulatorUpdate(mode="ship", situation="combat")))
    assert (status.scenario, status.repeat) == target("ship", "combat")
    assert not status.active
    beat = next(item for item in status.scenarios if item.id == status.scenario).beats[status.repeat]
    assert (beat.mode, beat.situation) == ("ship", "combat")
    with pytest.raises(HTTPException) as error:
        asyncio.run(WingmanCore.update_sc_simulator(core, ScSimulatorUpdate(mode="on_foot", situation="eva")))
    assert error.value.status_code == 400


def _beat(controller, label: str) -> int:
    return next(i for i, (_, _, item, _, _) in enumerate(controller.simulator._line.spans) if item.label == label)


GAME_INJURY = ('<2026-09-28T10:00:05.000Z> [Notice] <SHUDEvent_OnNotification> Added notification '
               '"Minor Injury Detected - Right leg - Tier 3 Treatment Required : " [39] to queue. New queue size: 1, '
               'MissionId: [00000000-0000-0000-0000-000000000000], ObjectiveId: []\n')


def test_skills_read_the_simulated_game_log_while_the_simulator_stands_in_for_the_game(reader, telemetry, tmp_path):
    import sqlite3

    from services.sc_telemetry.simulator_control import SimulatorController
    from tests.star_citizen.gamelog import FIRST, LOGIN, until, write_game_log
    from wingmen.facade import SkillScGameLog

    game_log = write_game_log(tmp_path, FIRST, LOGIN, GAME_INJURY)
    controller = SimulatorController()
    controller.simulator.update(scenario="on-foot-combat", playing=False)
    log = SkillScGameLog()
    heard = []
    result = {}

    async def run():
        await reader.start(str(tmp_path / "game"))
        await until(lambda: reader.recent(10, {"injury"}))
        subscription = log.on("injury", heard.append)
        await controller.set_active(True)
        controller.simulator.update(beat=_beat(controller, "Area clear"))
        await until(lambda: len(heard) >= 2)
        result["simulated"] = (log.available, log.environment, log.state(), log.recent(50))
        # The game's log is read on meanwhile, and none of it reaches a skill.
        with game_log.open("a") as stream:
            stream.write(GAME_INJURY.replace("10:00:05", "10:00:09").replace("Right leg", "Head"))
        await until(lambda: "head" in (reader.state("LIVE") or {}).get("injuries", {}))
        await asyncio.sleep(0.2)
        result["heard"] = list(heard)
        await controller.set_active(False)
        result["game"] = (log.environment, log.state(), log.recent(50))
        database = reader.database_path
        subscription.unsubscribe()
        await reader.stop()
        await telemetry.stop()
        with sqlite3.connect(database) as db:
            result["history"] = {row[0] for row in db.execute("SELECT environment FROM events")}

    asyncio.run(run())
    available, environment, state, recent = result["simulated"]
    assert available and environment == "SIMULATOR" and state["environment"] == "SIMULATOR"
    assert set(state["injuries"]) == {"torso", "leftArm"}
    assert {event.environment for event in recent} == {"SIMULATOR"}
    assert {event.environment for event in result["heard"]} == {"SIMULATOR"}
    assert len([event for event in result["heard"] if event.type == "injury"]) == 2

    environment, state, recent = result["game"]
    assert environment == "LIVE" and set(state["injuries"]) == {"rightLeg", "head"}
    assert {event.environment for event in recent} == {"LIVE"}
    assert result["history"] == {"LIVE"}  # nothing simulated in the real history


def test_the_simulated_log_reaches_no_skill_while_the_simulator_only_previews():
    from services.sc_gamelog.service import ScGameLogService

    ScGameLogService._instance = None
    try:
        controller = SimulatorController()
        controller.simulator.update(scenario="on-foot-combat", playing=False)
        controller.simulator.update(beat=_beat(controller, "Area clear"))
        controller.preview()
        service = ScGameLogService()
        assert not service.available and service.state() is None and service.recent() == []
    finally:
        ScGameLogService._instance = None


def test_the_simulated_incapacitated_notice_tells_the_telemetry_once(telemetry, monkeypatch):
    from services.sc_gamelog.service import ScGameLogService
    from services.sc_telemetry.service import ScTelemetryService
    from tests.star_citizen.gamelog import until

    told = []
    monkeypatch.setattr(ScTelemetryService, "incapacitated", lambda self, _event=None: told.append(_event))
    ScGameLogService._instance = None
    controller = SimulatorController()
    controller.simulator.update(scenario="tour", playing=False)

    async def run():
        await controller.set_active(True)
        controller.simulator.update(beat=_beat(controller, "Incapacitated"))
        await until(lambda: told)
        await asyncio.sleep(0.2)
        await controller.set_active(False)

    try:
        asyncio.run(run())
    finally:
        ScGameLogService._instance = None
    assert len(told) == 1 and told[0].type == "incapacitated" and told[0].environment == "SIMULATOR"


def test_switching_the_telemetry_off_stops_the_simulator_that_stood_in_for_the_game(telemetry):
    from wingman_core import WingmanCore

    class Controller:
        active = True

        async def set_active(self, active):
            self.active = active

    controller = Controller()
    settings = SimpleNamespace(
        sc_telemetry=SimpleNamespace(enabled=False, port=2942, actions=False),
        star_citizen=SimpleNamespace(plays=True, game_path=""),
    )
    core = SimpleNamespace(
        _sc_simulator=lambda: controller,
        printr=SimpleNamespace(print=lambda *args, **kwargs: None),
        secret_keeper=SimpleNamespace(secrets={}),
    )

    telemetry._enabled = True
    asyncio.run(WingmanCore._apply_sc_telemetry_settings(core, settings))
    assert controller.active is False

    # Already off: a simulator started for a look stays on.
    controller.active = True
    asyncio.run(WingmanCore._apply_sc_telemetry_settings(core, settings))
    assert controller.active is True
