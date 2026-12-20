"""The dev-mode simulator: a developer plays scenarios into Core, jumps to their beats and pins values by hand."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.sc_telemetry.simulator_control import SimulatedReader, Simulator, scenarios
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


def test_pinned_values_hold_whatever_the_timeline_does():
    clock = Clock()
    simulator = Simulator("demo", clock=clock)
    simulator.update(pin={"hull": 0.3, "misl": "MAJOR_FLASHING"})

    for _ in range(5):
        clock.now += 40
        state = simulator.state()
        assert state["hull"] == 0.3 and state["misl"] == "MAJOR_FLASHING"
    simulator.update(unpin=["misl"])
    assert simulator.state()["misl"] == "NOMINAL" and simulator.state()["hull"] == 0.3
    simulator.update(unpin_all=True)
    assert simulator.status()["overrides"] == {}


def test_values_outside_a_control_are_refused_or_clamped():
    simulator = Simulator("demo", clock=Clock())
    with pytest.raises(ValueError):
        simulator.update(pin={"misl": "EXPLODING"})
    with pytest.raises(ValueError):
        simulator.update(pin={"no_such_key": 1})
    simulator.update(pin={"speed": 99_999})
    assert simulator.state()["speed"] == 1300.0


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


def test_the_simulator_is_only_there_in_dev_mode():
    from wingman_core import WingmanCore

    core = SimpleNamespace(settings_service=SimpleNamespace(settings=SimpleNamespace(debug_mode=False)))
    with pytest.raises(HTTPException) as refused:
        WingmanCore._sc_simulator(core)
    assert refused.value.status_code == 403
    core.settings_service.settings.debug_mode = True
    assert WingmanCore._sc_simulator(core) is not None


def test_switching_dev_mode_off_stops_the_simulator(monkeypatch):
    from services.sc_telemetry.simulator_control import SimulatorController

    controller = SimulatorController()
    switched = []

    async def set_active(active):
        switched.append(active)
        controller.active = active

    monkeypatch.setattr(controller, "set_active", set_active)
    controller.active = True
    asyncio.run(controller.follow_dev_mode(True))
    assert switched == []
    asyncio.run(controller.follow_dev_mode(False))
    assert switched == [False] and not controller.active


def test_the_service_reads_the_simulator_in_place_of_the_game_and_goes_back(telemetry):
    from services.sc_telemetry.simulator_control import SimulatorController
    from tests.star_citizen.gamelog import until

    controller = SimulatorController()
    controller.simulator.update(scenario="combat")

    async def run():
        await telemetry.simulate(controller)
        await until(lambda: telemetry.frame() is not None and telemetry.frames > 3)
        assert telemetry.status().vehicle and "Gladius" in telemetry.status().vehicle
        await telemetry.simulate(None)  # telemetry is off in the settings: nothing reads after the simulator
        assert not telemetry.running and telemetry.frame() is None

    asyncio.run(run())


def test_the_catalog_offers_only_situations_with_recordings_and_a_video():
    from services.sc_telemetry.simulator import CATALOG, SCENARIOS
    from services.sc_telemetry.simulator_control import scenarios
    from tests.star_citizen.telemetry import FIXTURES
    import os

    recorded = {name[:-len(".jsonl.gz")] for name in os.listdir(FIXTURES)}
    from services.sc_telemetry.situation import FOCUSES, VIEWS

    assert set(SCENARIOS) - {"tour"} <= {entry["id"] for entry in CATALOG}  # the tour is for tests and the CLI
    for entry in CATALOG:
        assert set(entry["recordings"]) <= recorded, entry["id"]
        assert entry["view"] in VIEWS
        assert all(focus is None or focus in FOCUSES[entry["view"]] for focus in entry["focuses"])
    offered = {item["id"] for item in scenarios() if item["playable"]}
    assert offered == {"on-foot", "demo", "transit", "power-restart"}
    assert all(item["beats"] for item in scenarios() if item["playable"])


def test_the_simulator_carries_out_the_default_wingmens_game_actions():
    from services.sc_telemetry.simulator_control import ACTIONS, Simulator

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
    assert sim.act("v_self_destruct") == "UNKNOWN_ACTION"

    sim.jump(0)  # on foot: no ship to act on
    sim.overrides.clear()
    assert sim.act("v_toggle_landing_system") == "FILTERED"
    templates = (Path(REPO_ROOT) / "templates" / "configs" / "Star Citizen" / "Computer.template.yaml").read_text()
    assert {line.split("action_name:")[1].strip() for line in templates.splitlines() if "action_name:" in line} \
        <= set(ACTIONS)
