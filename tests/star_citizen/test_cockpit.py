"""The cockpit's Game.log section, event log and alerts (services/sc_telemetry/cockpit.py), from the game and from the
simulator."""

import asyncio
from datetime import UTC, datetime
from types import MappingProxyType, SimpleNamespace

from services.sc_gamelog.service import GameEvent
from services.sc_telemetry.cockpit import CockpitWatch, from_gamelog, from_telemetry, gamelog_section, in_hand, merge
from services.sc_telemetry.events import make_event
from services.sc_telemetry.handler import Handler
from services.sc_telemetry.simulator import SCENARIOS, render, timeline
from services.sc_telemetry.simulator_control import SimulatedGameLog, Simulator, SimulatorController
from tests.star_citizen.gamelog import FIRST, LOGIN, until, write_game_log

T0 = 1_800_000_000.0

LIBRARY = SimpleNamespace(revision=0)
"""Core's cockpits, whose revision the live view carries."""


def log_event(kind: str, at: float, status: str = "observed", **data) -> GameEvent:
    return GameEvent(type=kind, status=status, time=datetime.fromtimestamp(at, UTC), environment="LIVE",
                     data=MappingProxyType(data), catching_up=False)


def hand(at: float, item: str, entity: str, port: str = "weapon_attach_hand_right") -> GameEvent:
    return log_event("attachment_received", at, player_name="TestPilot", port=port, item_short_name=item,
                     entity_id=entity)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_log_events_read_as_lines_for_the_cockpit():
    lines = from_gamelog([
        log_event("injury", T0, body_part="Left arm", severity="Moderate", tier=2),
        log_event("armistice_zone", T0 + 1, action="exited"),
        log_event("reward_earned", T0 + 2, status="confirmed", amount_auec=12500.0),
        log_event("shop_buy", T0 + 3, status="requested", item_name="burrito"),  # not confirmed yet
        log_event("user_login", T0 + 4, player_name="TestPilot"),
    ], "TestPilot")

    assert [(line["kind"], line["tone"], line["text"]) for line in lines] == [
        ("injury", "danger", "Moderate injury: left arm – tier 2"),
        ("armistice_zone_exited", "warning", "Left armistice zone – caution advised"),
        ("reward_earned", "good", "Reward +12,500 aUEC"),
    ]
    assert lines[0]["data"] == {"part": "left_arm", "severity": "moderate", "tier": 2}
    assert lines[2]["data"]["amount"] == 12500.0 and lines[0]["source"] == "log"


def test_a_fight_drawing_one_weapon_over_and_over_is_one_draw_and_one_holster():
    rifle = "behr_rifle_ballistic_01"
    lines = from_gamelog([
        hand(T0, rifle, "1"),
        hand(T0 + 6, rifle, "1", "wep_stocked_2"),
        hand(T0 + 9, rifle, "1"),
        hand(T0 + 20, rifle, "1", "wep_stocked_2"),
        hand(T0 + 22, "Drink_bottle_cruz_01_dark_a", "2"),
        hand(T0 + 23, rifle, "3", "wep_stocked_3"),  # a loadout filling its ports: never drawn, no holster
        GameEvent("attachment_received", "observed", datetime.fromtimestamp(T0 + 24, UTC), "LIVE",
                  MappingProxyType({"player_name": "SomeoneElse", "port": "weapon_attach_hand_right",
                                    "item_short_name": rifle, "entity_id": "9"}), False),
    ], "TestPilot")

    assert [(line["kind"], line["text"]) for line in lines] == [
        ("weapon_drawn", "Drew P4-AR Rifle"),
        ("weapon_holstered", "Holstered P4-AR Rifle"),
        ("item_in_hand", "In hand: CRUZ Dark"),
    ]
    assert lines[1]["at"] == T0 + 20


def test_one_moment_both_sources_report_keeps_the_telemetry_s_line():
    log = from_gamelog([log_event("jurisdiction_change", T0, jurisdiction="ArcCorp")], "TestPilot")
    same = from_telemetry(make_event("jurisdiction_changed", T0 + 2, place="ArcCorp"))
    later = from_telemetry(make_event("jurisdiction_changed", T0 + 300, place="Crusader Security"))
    shields = from_telemetry(make_event("shields_down", T0 + 1))

    events = merge(log, [same, later, shields])

    assert [(e["source"], e["kind"]) for e in events] == [
        ("telemetry", "jurisdiction_changed"), ("telemetry", "jurisdiction_changed"), ("telemetry", "shields_down")]
    assert events[0]["text"] == "Entered Crusader Security jurisdiction" and events[2]["tone"] == "danger"
    assert len(merge([from_telemetry(make_event("landed", T0 + i)) for i in range(30)])) == 20


def test_the_log_state_reads_as_the_cockpit_s_section_and_a_respawn_heals():
    state = {
        "environment": "LIVE", "player_name": "TestPilot", "armistice": False, "restricted": None,
        "monitored": True, "jurisdiction": "ArcCorp", "location_name": "ARC-L1", "location_status": "departed",
        "system": "Stanton", "ship": "Drake Cutter", "own_ship": True,
        "injuries": {"torso": {"severity": "Minor", "tier": 3}, "head": {"severity": "Severe", "tier": None}},
        "active_missions": {"m1": {"mission_id": "m1", "name": "Delivery", "objectives": ["Deliver the box"]}},
        "observations": {},
    }
    events = [log_event("injury", T0 + 5, body_part="Torso", severity="Minor", tier=3),
              log_event("injury", T0, body_part="Head", severity="Severe")]

    section = gamelog_section(state, events)
    assert section["injuries"] == [{"part": "head", "severity": "severe", "tier": None, "since": T0},
                                   {"part": "torso", "severity": "minor", "tier": 3, "since": T0 + 5}]
    assert section["location"] is None  # departed: no longer there
    assert section["contracts"] == [{"id": "m1", "name": "Delivery", "objectives": ["Deliver the box"]}]
    assert (section["armistice"], section["monitored"], section["own_ship"]) == (False, True, True)
    # The telemetry saw a respawn after the head injury: a new body, only the later injury is left.
    assert [i["part"] for i in gamelog_section(state, events, cleared_at=T0 + 2)["injuries"]] == ["torso"]
    assert gamelog_section(None, [])["available"] is False


def test_what_the_player_holds():
    rifle, tool = hand(T0, "behr_rifle_ballistic_01", "9"), hand(T0 + 5, "grin_multitool_01", "7")
    holds = lambda *events, **rest: (in_hand(reversed(events), "TestPilot", **rest) or {}).get("class_name")
    assert holds() is None
    assert in_hand([rifle], "TestPilot") == {"item": "P4-AR Rifle", "class_name": "behr_rifle_ballistic_01", "since": T0}
    assert holds(rifle, tool) == "grin_multitool_01"
    # Tools go to the belt, not to a holster.
    assert holds(rifle, tool, hand(T0 + 6, "grin_multitool_01", "7", "utility_attach_1")) is None
    # Something else put away leaves the hand as it is; so does what another player draws.
    assert holds(rifle, hand(T0 + 6, "utfl_melee_01", "5", "utility_attach_2")) == "behr_rifle_ballistic_01"
    other = log_event("attachment_received", T0 + 7, player_name="Other", port="weapon_attach_hand_right",
                      item_short_name="klwe_pistol_energy_01", entity_id="3")
    assert holds(rifle, other) == "behr_rifle_ballistic_01"
    # Downed or in a new body, the hands are empty.
    assert holds(rifle, log_event("incapacitated", T0 + 8)) is None
    assert holds(rifle, since=T0 + 9) is None


def play(scenario: str, seconds: float, step: float = 0.25):
    """The scenario's frames through a handler and the cockpit's watch: (entries, alerts at each step)."""
    line = timeline(scenario, 8.0)
    handler, watch = Handler(), CockpitWatch()
    entries, alerts = [], []
    t = 0.0
    while t < min(seconds, line.duration):
        handler.update(render(line.at(t), t), T0 + t)
        entries += watch.update(handler.latest, T0 + t, handler)
        alerts.append((t, [alert["id"] for alert in watch.alerts]))
        t += step
    return line, entries, alerts


def test_gear_left_down_after_take_off_warns_once_and_an_approach_with_it_down_does_not():
    line, entries, alerts = play("flight", 1e9)
    assert [e["kind"] for e in entries] == ["gear_down_airborne"]
    took_off = next(start for start, item in line.beat_starts() if item.label.startswith("Lifting off"))
    assert entries[0]["at"] - T0 >= took_off + 10
    warned = [t for t, ids in alerts if "gear_down_airborne" in ids]
    approach = next(start for start, item in line.beat_starts() if item.label == "Approach")
    assert warned and max(warned) < approach  # gone with the gear up, not back on the approach


def test_a_missile_inbound_is_a_critical_alert_ahead_of_the_rest():
    line, entries, alerts = play("combat", 60)
    assert "missile_inbound" in [e["kind"] for e in entries]
    assert next(e for e in entries if e["kind"] == "missile_inbound")["tone"] == "critical"
    during = next(ids for _, ids in alerts if "missile_inbound" in ids)
    assert during[0] == "missile_inbound" and "locked_on" in during
    assert "missile_inbound" not in alerts[-1][1]


def test_every_record_a_scenario_writes_is_read_by_the_game_log_rules():
    for scenario in SCENARIOS:
        log = SimulatedGameLog()
        for _, _, item, _, _ in timeline(scenario, 8.0).spans:
            for record in item.records:
                assert log.write(record, T0), (scenario, item.label, record)


def test_the_simulated_fight_on_foot_leaves_injuries_and_a_jump_back_rewrites_the_log():
    simulator = Simulator("on-foot-combat", clock=Clock())
    index = next(i for i, (_, _, item, _, _) in enumerate(simulator._line.spans) if item.label == "Area clear")
    simulator.jump(index)
    simulator.state()
    section = gamelog_section(simulator.log.state(), simulator.log.recent())
    assert [(i["part"], i["severity"], i["tier"]) for i in section["injuries"]] == [
        ("torso", "minor", 3), ("left_arm", "severe", 1)]
    kinds = [line["kind"] for line in from_gamelog(reversed(simulator.log.recent()), "MacPilot")]
    assert kinds[0] == "weapon_drawn" and kinds[-1] == "weapon_holstered" and "bleeding" in kinds

    simulator.jump(1)  # taking fire from the gate: only the first hit so far
    simulator.state()
    assert list(simulator.log.state()["injuries"]) == ["torso"]


def test_the_simulator_s_cockpit_view_has_its_log_events_and_alerts():
    from wingman_core import WingmanCore

    controller = SimulatorController()
    controller.simulator.update(scenario="combat", playing=False)
    missile = next(i for i, (_, _, item, _, _) in enumerate(controller.simulator._line.spans)
                   if item.label.startswith("Missile inbound"))
    core = SimpleNamespace(cockpit_library=LIBRARY, _cockpit_attribution=lambda: False, _sc_simulator=lambda: controller)
    WingmanCore.get_sc_simulator_live(core)  # the first frame is the handler's baseline
    controller.simulator.update(beat=missile)
    live = WingmanCore.get_sc_simulator_live(core)

    assert live.alerts[0].id == "missile_inbound" and live.alerts[0].tone == "critical"
    assert live.gamelog.available and live.gamelog.source == "simulator" and live.gamelog.ship == "Aegis Gladius"
    assert [c.name for c in live.gamelog.contracts] == ["Bounty: Hostile Scout"]
    kinds = [event.kind for event in live.events]
    assert {"missile_inbound", "mission_accepted", "ship_entered"} <= set(kinds)
    assert [event.at for event in live.events] == sorted((event.at for event in live.events), reverse=True)


def test_the_preview_of_a_fight_on_foot_shows_its_injuries():
    from wingman_core import WingmanCore

    live = WingmanCore.get_sc_telemetry_preview(SimpleNamespace(cockpit_library=LIBRARY, _cockpit_attribution=lambda: False), "on_foot", "combat")
    assert live.gamelog.source == "preview"
    assert {(i.part, i.tier) for i in live.gamelog.injuries} == {("torso", 3), ("left_arm", 1)}
    assert any(event.text == "Drew P4-AR Rifle" for event in live.events)


INJURY = ('<2026-09-28T10:00:05.000Z> [Notice] <SHUDEvent_OnNotification> Added notification '
          '"Minor Injury Detected - Right leg - Tier 3 Treatment Required : " [39] to queue. New queue size: 1, '
          'MissionId: [00000000-0000-0000-0000-000000000000], ObjectiveId: []\n')


def test_the_live_view_carries_the_game_s_log(reader, telemetry, tmp_path):
    from wingman_core import WingmanCore

    write_game_log(tmp_path, FIRST, LOGIN, INJURY)
    core = SimpleNamespace(cockpit_library=LIBRARY, _cockpit_attribution=lambda: False, _sc_simulator=SimulatorController)
    core._sc_cockpit = lambda service: WingmanCore._sc_cockpit(core, service)

    async def run():
        await reader.start(str(tmp_path / "game"))
        await until(lambda: reader.recent(10, {"injury"}))
        live = WingmanCore.get_sc_telemetry_live(core)
        await reader.stop()
        return live

    live = asyncio.run(run())
    assert not live.live and live.alerts == []
    assert live.gamelog.source == "game" and live.gamelog.environment == "LIVE"
    assert [(i.part, i.severity, i.tier) for i in live.gamelog.injuries] == [("right_leg", "minor", 3)]
    assert live.events[0].text == "Minor injury: right leg – tier 3"
