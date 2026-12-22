import asyncio
from unittest.mock import AsyncMock

import pytest

from api.interface import CommandConfig, StarCitizenAction
from services.action_confirmation import Confirmation
from services.action_origin import player_action, player_initiated
from services.command_executor import ActionFailure, CommandExecutor
from services.sc_telemetry.handler import Handler
from services.sc_telemetry.setup import Setup
from tests.star_citizen.gamelog import until


def test_sdk_presence_contract_cache_and_action_rejections(telemetry, game):
    async def run():
        await telemetry.apply_settings(True, "", passphrase="test", actions=True)
        try:
            await until(lambda: game.calls == 1)
            for i, contract in enumerate(
                [
                    {"revision": 1, "details": {"title": "Test"}},
                    {"revision": 1},
                    {"revision": 2},
                    {},
                ],
                1,
            ):
                game.send(
                    {
                        "header": {"sequence": str(2**60 + i)},
                        "actor": {"state": {"tracked_contract": contract}},
                        "vehicle": {"state": {"flight": {"instruments": {"altitude": 0}}}},
                    }
                )
                await until(lambda: telemetry.frames >= i)
                snapshot = telemetry.snapshot()
                assert snapshot["sequence"] == 2**60 + i
                assert snapshot["contract"] == telemetry.tracked_contract()
                assert telemetry.history()
                raw = telemetry.frame()
                assert raw["header"]["sequence"] == 2**60 + i
                instruments = raw["vehicle"]["state"]["flight"]["instruments"]
                assert instruments["altitude"] == 0 and "quantum_fuel" not in instruments
                if i < 3:
                    assert telemetry.tracked_contract()["details"]["title"] == "Test"
                    telemetry.tracked_contract()["details"].clear()
                elif i == 3:
                    # A new revision without details keeps the old ones, marked pending (contract.rs).
                    assert telemetry.tracked_contract() == {
                        "revision": 2, "details": {"title": "Test"}, "details_revision": 1, "pending": True}
                else:
                    assert telemetry.tracked_contract() is None
            assert await telemetry.trigger("lights") == "PLAYER_REQUIRED"
            # Not allowed in the settings: nothing reaches the game, whoever asks.
            await telemetry.apply_settings(True, "", passphrase="test", actions=False)
            with player_action():
                assert await telemetry.trigger("lights") == "NOT_ALLOWED"
            await telemetry.apply_settings(True, "", passphrase="test", actions=True)
            with player_action():
                assert await telemetry.trigger("lights", 150) == "HOLD_NOT_ALLOWED"
                assert await telemetry.trigger("lights") == "RATE_LIMITED"
            assert game.triggered == ["lights"]
            # A hold of 0, stored by older editors, is a plain press: the game gets no hold at all.
            with player_action():
                await asyncio.sleep(0.25)
                await telemetry.trigger("lights", 0)
            assert game.holds == [None, None]
        finally:
            await telemetry.stop()
        # Without the game, the list it gave last stays, for setting up commands.
        assert [a["action_name"] for a in telemetry.actions()] == ["lights"] and telemetry.frame() is None

    asyncio.run(run())


def test_sdk_shields_and_travel_supersede_warning_lights():
    handler = Handler()
    ship = {"name": "Cutter", "shields": {"level": 1}, "quantum_travel": {"state": "QUANTUM_TRAVEL_STATE_IDLE"}}
    frame = {"vehicle": {"state": ship}}
    assert handler.update(frame, 0) == []
    ship["shields"]["level"] = 0.18
    ship["quantum_travel"] = {
        "state": "QUANTUM_TRAVEL_STATE_TRAVELING",
        "destination": {"display_name": "ArcCorp"},
    }
    events = {e.type: e for e in handler.update(frame, 0.05)}
    assert events["jump_started"].data["destination"] == "ArcCorp"
    assert events["shields_low"].data["percent"] == 18
    ship["shields"] = {}
    assert [e.type for e in handler.update(frame, 0.1)] == ["shields_down"]


def test_setup_preserves_unknown_lines_and_can_rollback(tmp_path):
    (tmp_path / "LIVE").mkdir()
    path = tmp_path / "LIVE/user.cfg"
    original = b"\xef\xbb\xbf# custom\r\nunknown = \xff\r\n Server.Game.Telemetry.Enabled=0\r\n"
    path.write_bytes(original)
    setup = Setup(str(tmp_path), ["LIVE"], False)
    setup.write()
    result = path.read_bytes()
    assert result.startswith(original.split(b" Server")[0])
    assert result.lower().count(b"telemetry.enabled") == 1
    assert b"trigger.actions.enabled = 0" in result and setup.secret.encode() in result
    assert next(path.parent.glob("*.bak")).read_bytes() == original
    setup.rollback()
    assert path.read_bytes() == original
    with pytest.raises(ValueError):
        Setup(str(tmp_path), ["../LIVE"], True)


def test_setup_keeps_the_passphrase_wingman_has_and_switches_actions_both_ways(tmp_path):
    (tmp_path / "LIVE").mkdir()
    path = tmp_path / "LIVE/user.cfg"
    Setup(str(tmp_path), ["LIVE"], True, "typed by the player").write()
    assert b"passphrase = typed by the player" in path.read_bytes()
    assert b"trigger.actions.enabled = 1" in path.read_bytes()

    Setup(str(tmp_path), ["LIVE"], False, "typed by the player").write()
    result = path.read_bytes()
    assert b"trigger.actions.enabled = 0" in result and b"enabled = 1" in result
    assert result.count(b"trigger.actions") == 1
    # Nothing usable kept: a new one, never an empty or broken passphrase in the game.
    for kept in ("", "x" * 129, "tab\there"):
        assert len(Setup(str(tmp_path), ["LIVE"], False, kept).secret) == 64


def test_confirmation_identity_expiry_and_target(monkeypatch):
    from services import action_confirmation as module
    from services.action_confirmation import EARLY, LATE, STALE, UNCLEAR

    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    slot = Confirmation()
    action = StarCitizenAction(action_name="lights")
    prompt = slot.reserve("Lights?", action, (1,), "test")
    action.action_name = "changed"
    # While the question is still being said, a yes is ignored and the proposal stays.
    assert slot.consume((1,), answer="yes", voice=True) == (prompt, EARLY)
    assert slot.open(prompt, 15)
    assert not slot.reserve("Other?", action, (1,), "test")
    assert slot.consume((1,), answer=True, button="stale") is None
    assert slot.consume((1,), answer="yes", voice=True, heard_at=clock[0] - 1) == (prompt, EARLY)
    proposal, yes = slot.consume((1,), answer="Ja!")
    assert yes is True and proposal.action.action_name == "lights"
    assert slot.consume((1,), answer=True, button=prompt.id) is None

    def ask(seconds=15, target=(1,), voice=True):
        proposal = slot.reserve("Again?", action, target, "test")
        slot.open(proposal, seconds, voice=voice)
        return proposal

    ask(target=(2,))
    assert slot.consume((1,), answer="yes")[1] == STALE
    ask()
    assert slot.consume((1,), answer="yesterday")[1] == UNCLEAR
    assert slot.consume((1,), answer="yes") is None  # dropped: the next yes is a new request
    ask(seconds=10)
    clock[0] += 12
    assert slot.consume((1,), answer="yes")[1] == LATE
    ask(seconds=10)
    clock[0] += 10 + module.LATE_S + 1
    assert slot.consume((1,), answer="yes") is None  # long after: a new request, not an answer


def test_a_question_that_was_not_spoken_is_answered_only_by_button_or_text():
    slot = Confirmation()
    proposal = slot.reserve("Lights?", StarCitizenAction(action_name="lights"), (1,), "test")
    slot.open(proposal, 15, voice=False)
    assert not slot.listening
    assert slot.consume((1,), answer="yes", voice=True) is None
    assert slot.consume((1,), answer="yes") == (proposal, True)  # typed in the chat
    proposal = slot.reserve("Lights?", StarCitizenAction(action_name="lights"), (1,), "test")
    slot.open(proposal, 15, voice=False)
    assert slot.consume((1,), answer=False, button=proposal.id) == (proposal, False)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Yes.", True), ("yes please", True), ("Yeah", True), ("ok", True), ("do it", True), ("go ahead", True),
        ("Ja bitte", True), ("jawohl", True), ("mach das", True), ("Computer, ja", True), ("oui", True),
        ("vas-y", True), ("sí", True), ("claro", True),
        ("no", False), ("nope", False), ("Nee", False), ("nö", False), ("cancel", False), ("lass es", False),
        ("nein danke", False), ("never mind", False), ("non", False), ("no gracias", False),
        ("yes no", None), ("yesterday", None), ("what is my fuel", None), ("ja aber erst die Landung", None),
        ("", None),
    ],
)
def test_short_answers_are_understood_in_every_client_language(text, expected):
    from services.action_confirmation import classify

    assert classify(text, "Computer") is expected


def test_background_tasks_lose_permission_and_commands_are_checked_before_wait(monkeypatch):
    async def run():
        async def late():
            await asyncio.sleep(0)
            return player_initiated()

        with player_action():
            assert await asyncio.to_thread(player_initiated)
            task = asyncio.create_task(late())
        assert not await task
        audio = AsyncMock()
        executor = CommandExecutor(None, audio, "Test", None)
        command = CommandConfig(name="Test", actions=[{"wait": 1}, {"sc_action": {"action_name": "v_lights"}}])
        sleep = AsyncMock()
        monkeypatch.setattr("services.command_executor.time.sleep", sleep)
        _, result = await executor.execute_command(command)
        assert isinstance(result, ActionFailure)
        sleep.assert_not_called()

    asyncio.run(run())


def test_new_context_fields_do_not_emit_on_the_initial_sample():
    handler = Handler()
    actor = {
        "crime_stat": 0,
        "location": {"hierarchy": [{"display_name": "A"}]},
        "tracked_contract": {"revision": 1, "details": {"current_objective": {"text": "Start"}}},
    }
    frame = {"actor": {"state": actor}}
    assert not handler.update(frame, 0)
    actor["tracked_contract"] = {"revision": 1}
    assert not handler.update(frame, 1)
    actor.update(
        crime_stat=1,
        location={"hierarchy": [{"display_name": "B"}]},
        tracked_contract={"revision": 2, "details": {"current_objective": {"text": "Land"}}},
    )
    assert {e.type for e in handler.update(frame, 2)} == {
        "crime_stat_changed",
        "location_changed",
        "objective_changed",
    }


def test_migration_keeps_player_choices_and_command_order():
    from types import SimpleNamespace
    from services.migrations.migration_3217_to_330 import Migration3217To330
    from api.interface import ScTelemetrySettings

    migration = Migration3217To330(SimpleNamespace(config_manager=None, system_manager=None, templates_dir=None))
    settings = migration.migrate_settings({"sc_telemetry": {"enabled": False, "port": 5555}})
    config = ScTelemetrySettings(**settings["sc_telemetry"])
    assert not config.enabled and config.port == 5555
    old = {"commands": [{"name": "Wait", "actions": [{"wait": 1}, {"wait": 2}]}]}
    migrated = migration.migrate_wingman(old)
    assert [a.wait for a in CommandConfig(**migrated["commands"][0]).actions] == [1, 2]


def test_subscriber_and_its_thread_never_inherit_player_authority(telemetry, game):
    from services.threading_utils import threaded_execution

    async def run():
        seen = []

        async def receive(frame):
            seen.append(player_initiated())
            thread = threaded_execution(lambda: seen.append(player_initiated()))
            await asyncio.to_thread(thread.join, 1)
            seen.append(await telemetry.trigger("lights"))

        await telemetry.apply_settings(True, "", passphrase="test", actions=True)
        try:
            with player_action():
                off = telemetry.subscribe_state(receive, interval=0.2, raw=True)
                await until(lambda: game.calls == 1)
                game.send({"header": {"sequence": "10"}})
                await until(lambda: len(seen) == 3)
                off()
                assert player_initiated()
                assert seen == [False, False, "PLAYER_REQUIRED"]
                assert game.triggered == []
        finally:
            await telemetry.stop()

    asyncio.run(run())


def test_auth_lockout_retries_without_marking_the_secret_wrong(telemetry, game):
    import grpc
    from api.enums import ScTelemetryState

    async def run():
        game.probe_error = grpc.StatusCode.RESOURCE_EXHAUSTED
        await telemetry.apply_settings(True, "", passphrase="test")
        try:
            await until(lambda: game.probes > 1)
            assert telemetry.status().state == ScTelemetryState.WAITING
            game.probe_error = None
            await until(lambda: game.calls == 1)
            assert telemetry.status().state == ScTelemetryState.CONNECTED
        finally:
            await telemetry.stop()

    asyncio.run(run())


def test_set_up_in_names_the_versions_that_will_answer_with_this_passphrase(tmp_path):
    from services.sc_telemetry.setup import set_up_in

    for env in ("LIVE", "PTU", "EPTU"):
        (tmp_path / env).mkdir()
    Setup(str(tmp_path), ["LIVE"], False, "ours").write()
    (tmp_path / "PTU/user.cfg").write_bytes(
        b"\xef\xbb\xbfServer.Game.Telemetry.Enabled = 1\r\nserver.game.telemetry.passphrase = other\r\n"
    )
    (tmp_path / "EPTU/user.cfg").write_bytes(b"server.game.telemetry.passphrase = ours\n")

    assert set_up_in(str(tmp_path), "ours") == ["LIVE"]
    assert set_up_in(str(tmp_path), "other") == ["PTU"]
    assert set_up_in(str(tmp_path), "") == [] and set_up_in("", "ours") == []
