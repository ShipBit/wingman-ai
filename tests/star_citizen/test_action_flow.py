"""The way from a game event to a game action: the Wingman asks, the player answers, and only a deliberate answer
runs it. Also what the player hears when an action does not run."""

import asyncio
from os import path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.interface import CommandConfig, StarCitizenAction
from services.action_confirmation import Confirmation
from services.action_origin import player_action, player_initiated
from services.command_executor import ActionFailure, CommandExecutor
from services.printr import Printr
from tests.star_citizen.gamelog import until
from wingmen.wingman import Wingman


class _Hud:
    def __init__(self, _wingman):
        pass

    async def show_message(self, *args, **kwargs):
        return True


def _wingman(spoken=True, finished=True, command=None):
    """Just what propose_action and finish_answer use of a Wingman."""
    said = []

    async def play_to_user(text, *args, **kwargs):
        said.append(text)
        return spoken

    async def until_said():
        return finished

    executor = SimpleNamespace(get_command=lambda name: command)
    wingman = SimpleNamespace(
        name="Computer",
        _unloaded=False,
        _confirmation=Confirmation(),
        _questions={},
        _notes=[],
        command_executor=executor,
        play_to_user=play_to_user,
        _until_said=until_said,
        local_ai_service=None,
        settings=SimpleNamespace(sc_telemetry=SimpleNamespace(confirmation_seconds=15)),
        config=SimpleNamespace(prompts=SimpleNamespace(backstory="")),
        said=said,
    )
    wingman.claim_answer = lambda **answer: Wingman.claim_answer(wingman, **answer)
    wingman.finish_answer = lambda claimed: Wingman.finish_answer(wingman, claimed)
    return wingman


@pytest.fixture(autouse=True)
def quiet_hud(monkeypatch):
    monkeypatch.setattr("wingmen.facade.SkillHud", _Hud)


@pytest.mark.parametrize("spoken, finished, voice_counts", [(True, True, True), (False, True, False), (True, False, False)])
def test_the_voice_window_opens_only_once_the_question_was_said_to_the_end(spoken, finished, voice_counts):
    async def run():
        wingman = _wingman(spoken, finished)
        action = StarCitizenAction(action_name="lights")
        assert await Wingman.propose_action(wingman, action)
        # Without a model the question falls back to the action's name; never empty, never a status code.
        assert wingman.said == ["lights?"]
        assert wingman._confirmation.listening is voice_counts
        claimed = Wingman.claim_answer(wingman, answer="yes", voice=True, heard_at=10**9)
        assert (claimed is not None) is voice_counts

    asyncio.run(run())


def test_an_unclear_answer_drops_the_proposal_and_leaves_a_note_for_the_model():
    async def run():
        wingman = _wingman()
        await Wingman.propose_action(wingman, StarCitizenAction(action_name="lights"), "Lights on?")
        claimed = Wingman.claim_answer(wingman, answer="what is my fuel", voice=True, heard_at=10**9)
        assert await Wingman.finish_answer(wingman, claimed) is False  # processed as a new request
        assert 'You had asked: "Lights on?"' in wingman._notes[0]
        assert Wingman.claim_answer(wingman, answer="yes") is None

    asyncio.run(run())


def test_an_approved_command_runs_with_player_authority_and_the_model_learns_it_ran():
    async def run():
        seen = []

        async def execute(command):
            seen.append(player_initiated())
            return None, "OK"

        command = CommandConfig(name="Lights", actions=[{"write": "l"}])
        wingman = _wingman(command=command)
        wingman.command_executor.execute_command = execute
        assert await Wingman.propose_action(wingman, "Lights", "Lights on?")
        claimed = Wingman.claim_answer(wingman, answer="Computer, ja bitte", voice=True, heard_at=10**9)
        assert await Wingman.finish_answer(wingman, claimed) is True
        assert seen == [True] and not player_initiated()
        assert "said yes; it ran" in wingman._notes[0]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("answer", "failed", "said"),
    [("yes", False, "Engines are off."), ("yes", True, "Sorry: too fast."), ("no", False, None), ("my fuel?", False, None)],
)
def test_an_answer_takes_the_buttons_away_and_a_yes_is_answered_in_words(monkeypatch, answer, failed, said):
    async def run():
        async def execute(command):
            return None, ActionFailure("It did not run: too fast.", "too fast") if failed else "OK"

        async def write(wingman, template, user, question, **values):
            return {"action-done": "Engines are off.", "action-refused": f"Sorry: {values.get('reason')}."}[template]

        sent = AsyncMock()
        monkeypatch.setattr("services.action_speech._write", write)
        monkeypatch.setattr(Printr(), "_connection_manager", SimpleNamespace(broadcast=sent), raising=False)
        command = CommandConfig(name="Engines off", actions=[{"write": "u"}])
        wingman = _wingman(command=command)
        wingman.command_executor.execute_command = execute
        assert await Wingman.propose_action(wingman, "Engines off", "Engines off?")
        asked = wingman._confirmation._pending.id
        await Wingman.finish_answer(wingman, Wingman.claim_answer(wingman, answer=answer))
        settled = [c.args[0].proposal_id for c in sent.await_args_list if c.args and c.args[0].command == "action_answered"]
        assert settled == [asked]
        assert wingman.said[1:] == ([said] if said else [])

    asyncio.run(run())


def test_a_refused_action_is_said_in_words_never_as_a_status_code():
    async def run():
        refused = []

        async def on_refused(label, status):
            refused.append((label, status))
            return "Too fast, pilot."

        executor = CommandExecutor(None, AsyncMock(), "Test", None, on_refused=on_refused)
        command = CommandConfig(name="Lights", actions=[{"sc_action": {"action_name": "lights"}}])
        from services.sc_telemetry.service import ScTelemetryService

        original = ScTelemetryService.trigger

        async def rate_limited(self, name, hold_ms=None):
            return "RATE_LIMITED"

        ScTelemetryService.trigger = rate_limited
        try:
            with player_action():
                spoken, result = await executor.execute_command(command, is_instant=True)
                assert spoken == "Too fast, pilot." and refused == [("Lights", "RATE_LIMITED")]
                assert isinstance(result, ActionFailure) and "RATE_LIMITED" not in result
                # Called by the model: nothing is said here, the model puts the reason into words.
                spoken, result = await executor.execute_command(command)
                assert spoken is None and "too quickly" in result
        finally:
            ScTelemetryService.trigger = original

    asyncio.run(run())


def test_the_old_execute_action_entry_still_never_raises():
    async def run():
        executor = CommandExecutor(None, AsyncMock(), "Test", None)
        wingman = SimpleNamespace(command_executor=executor)
        command = CommandConfig(name="Lights", actions=[{"sc_action": {"action_name": "v_lights"}}])
        assert await Wingman.execute_action(wingman, command) is None  # refused outside a player turn, logged

    asyncio.run(run())


def test_a_bare_yes_goes_to_the_wingman_that_asked():
    from services.tower import Tower

    asking = SimpleNamespace(name="ATC", config=SimpleNamespace(name="ATC"), awaiting_answer=True)
    default = SimpleNamespace(name="Computer", config=SimpleNamespace(name="Computer"), awaiting_answer=False)
    tower = SimpleNamespace(wingmen=[default, asking])
    tower.get_addressed_wingman = lambda text: Tower.get_addressed_wingman(tower, text)
    tower.get_asking_wingman = lambda: Tower.get_asking_wingman(tower)
    tower.get_default_wingman = lambda: default
    assert Tower.get_wingman_from_text(tower, "yes") is asking
    assert Tower.get_wingman_from_text(tower, "Computer, yes") is default
    default.awaiting_answer = True  # two are asking: whoever is named, else the default
    assert Tower.get_wingman_from_text(tower, "yes") is default


def test_shipped_sequences_set_a_state_and_never_flip_one():
    """A sequence runs unattended. A toggle switches off what was already on: 'Launch Sequence' on a powered ship
    cut its power."""
    import yaml

    template = path.join(path.dirname(__file__), "..", "..", "templates", "configs", "Star Citizen",
                         "Computer.template.yaml")
    with open(template, encoding="utf-8") as handle:
        commands = yaml.safe_load(handle)["commands"]
    for command in commands:
        names = [a["sc_action"]["action_name"] for a in command["actions"] if a.get("sc_action")]
        # "Toggle Light Amplification" is one switch: its steps are the key combination it falls back on.
        if len(command["actions"]) > 1 and not command["name"].startswith("Toggle "):
            assert not [name for name in names if "toggle" in name], command["name"]


def test_shipped_commands_that_name_a_state_set_that_state():
    """'Shields On' on a ship whose shields are up must leave them up. A toggle behind such a name switches
    them off, and an eject must say in the config that it asks first."""
    import yaml

    from services.sc_telemetry.service import ASK_FIRST

    template = path.join(path.dirname(__file__), "..", "..", "templates", "configs", "Star Citizen",
                         "Computer.template.yaml")
    with open(template, encoding="utf-8") as handle:
        commands = yaml.safe_load(handle)["commands"]
    stated = [c for c in commands
              if c["name"].endswith((" On", " Off", " Up", " Down")) and not c["name"].startswith("Toggle")]
    assert stated
    for command in commands:
        names = [a["sc_action"]["action_name"] for a in command["actions"] if a.get("sc_action")]
        assert command.get("confirm") or not ASK_FIRST.intersection(names), command["name"]
        if command in stated:
            assert names and not [name for name in names if "toggle" in name], command["name"]


def _sequence_with_power_off(landed: bool | None):
    """Runs gear down, then power off, against a game that says whether the ship is on the ground."""
    from services.sc_telemetry.service import ScTelemetryService

    sent = []

    async def trigger(self, name, hold_ms=None):
        sent.append(name)
        return "OK"

    state = None if landed is None else {"vehicle": {"landed": landed}}
    original = ScTelemetryService.trigger, ScTelemetryService.state
    ScTelemetryService.trigger, ScTelemetryService.state = trigger, lambda self: state

    async def run():
        executor = CommandExecutor(None, AsyncMock(), "Test", None)
        command = CommandConfig(name="Landing", actions=[
            {"sc_action": {"action_name": "v_deploy_landing_system"}},
            {"sc_action": {"action_name": "v_power_set_thrusters_off"}},
            {"sc_action": {"action_name": "v_power_set_off"}}])
        with player_action():
            return await executor.execute_command(command)

    try:
        return sent, asyncio.run(run())[1]
    finally:
        ScTelemetryService.trigger, ScTelemetryService.state = original


def test_a_sequence_does_not_cut_power_while_the_ship_is_in_the_air():
    """Power off on a hovering ship drops it (PTU test, 2026-12-18)."""
    sent, result = _sequence_with_power_off(landed=False)
    assert sent == ["v_deploy_landing_system"]
    assert isinstance(result, ActionFailure) and "not on the ground" in result
    sent, result = _sequence_with_power_off(landed=True)
    assert sent[-1] == "v_power_set_off" and not isinstance(result, ActionFailure)
    # Without a ship readout nothing is known, and the sequence runs as it always did.
    assert _sequence_with_power_off(landed=None)[0][-1] == "v_power_set_off"


def test_a_power_cut_of_its_own_is_refused_above_a_planet_but_not_in_space(monkeypatch):
    """"Thrusters off" on a ship hovering over a planet drops it. In space the ship goes dark and drifts, which
    players do on purpose."""
    from services.sc_telemetry.service import ScTelemetryService

    sent = []

    async def trigger(self, name, hold_ms=None):
        sent.append(name)
        return "OK"

    monkeypatch.setattr(ScTelemetryService, "trigger", trigger)
    command = CommandConfig(name="Thrusters Off", actions=[{"sc_action": {"action_name": "v_power_set_thrusters_off"}}])

    def run(over_planet: bool):
        state = {"vehicle": {"landed": False}, "derived": {"in_planet_frame": over_planet}}
        monkeypatch.setattr(ScTelemetryService, "state", lambda self: state)

        async def go():
            with player_action():
                return await CommandExecutor(None, AsyncMock(), "Test", None).execute_command(command)

        return asyncio.run(go())[1]

    result = run(over_planet=True)
    assert isinstance(result, ActionFailure) and "not on the ground" in result and sent == []
    assert not isinstance(run(over_planet=False), ActionFailure) and sent == ["v_power_set_thrusters_off"]


def _executor_with(monkeypatch, commands, game_answers: str, **kwargs):
    """An executor whose keys go nowhere, against a game that answers every action with `game_answers`."""
    import services.command_executor as executor_module
    from services.sc_telemetry.service import ScTelemetryService

    pressed = []

    async def trigger(self, name, hold_ms=None):
        return game_answers

    monkeypatch.setattr(ScTelemetryService, "trigger", trigger)
    monkeypatch.setattr(ScTelemetryService, "state", lambda self: None)
    monkeypatch.setattr(executor_module, "keyboard", SimpleNamespace(
        press=pressed.append, release=lambda code: None, direct_event=lambda *a: None))
    monkeypatch.setattr(executor_module.time, "sleep", lambda _s: None)
    executor = CommandExecutor(SimpleNamespace(commands=commands), AsyncMock(), "Test", None, **kwargs)
    return executor, pressed


def test_a_command_that_needs_game_actions_is_only_offered_while_they_are_allowed(monkeypatch):
    """Without game actions it could only be refused, and the model would pick it over the key that works."""
    from services.sc_telemetry.service import ScTelemetryService

    commands = [
        CommandConfig(name="Speed Limiter On", actions=[{"sc_action": {"action_name": "v_ifcs_speed_limiter_on"}}]),
        CommandConfig(name="Shields On", actions=[
            {"sc_action": {"action_name": "v_power_set_shields_on"}, "keyboard": {"hotkey": "o"}}]),
        CommandConfig(name="Cycle Target", actions=[{"keyboard": {"hotkey": "t"}}]),
    ]
    executor, _ = _executor_with(monkeypatch, commands, "NOT_ALLOWED")

    def offered(allowed: bool):
        monkeypatch.setattr(ScTelemetryService, "actions_possible", property(lambda self: allowed))
        return executor.get_tool_definition()["function"]["parameters"]["properties"]["command_name"]["enum"]

    assert offered(False) == ["Shields On", "Cycle Target"]
    assert offered(True) == ["Speed Limiter On", "Shields On", "Cycle Target"]


def test_a_state_set_by_its_toggle_key_is_not_reported_as_that_state(monkeypatch):
    """"Shields on" by key switches them off when they were on. The model is told that only a key was pressed,
    in its tool result and in the history of a command that ran without it."""
    from services.command_executor import KeyFallback

    recorded = []

    async def on_add_forced_commands(commands, results):
        recorded.append(([c.name for c in commands], results))

    shields = CommandConfig(name="Shields On", instant_activation=["Shields on"], actions=[
        {"sc_action": {"action_name": "v_power_set_shields_on"}, "keyboard": {"hotkey": "o"}}])
    decoupled = CommandConfig(name="Toggle Decoupled Mode", actions=[
        {"sc_action": {"action_name": "v_ifcs_vector_decoupling_toggle"}, "keyboard": {"hotkey": "c"}}])

    async def run(game_answers: str):
        executor, pressed = _executor_with(
            monkeypatch, [shields, decoupled], game_answers, on_add_forced_commands=on_add_forced_commands)
        with player_action():
            by_model = (await executor.execute_command(shields))[1]
            toggle = (await executor.execute_command(decoupled))[1]
            await executor.try_instant_activation("Shields on.")
        return by_model, toggle, pressed

    by_model, toggle, pressed = asyncio.run(run("NOT_ALLOWED"))
    assert isinstance(by_model, KeyFallback) and "not known" in by_model and pressed == ["o", "c", "o"]
    # A command that says it toggles claims no state: nothing to add.
    assert toggle == "OK" and not isinstance(toggle, KeyFallback)
    assert recorded == [(["Shields On"], {"Shields On": by_model})]

    recorded.clear()
    by_model, _, pressed = asyncio.run(run("OK"))
    assert by_model == "OK" and not isinstance(by_model, KeyFallback) and pressed == []
    assert recorded == [(["Shields On"], {})]


def test_eject_and_self_destruct_are_sent_only_after_a_yes(telemetry, game):
    async def run():
        await telemetry.apply_settings(True, "", passphrase="test", actions=True)
        try:
            await until(lambda: game.calls == 1)
            with player_action():
                for name in ("v_eject", "v_emergency_exit", "v_self_destruct"):
                    assert await telemetry.trigger(name) == "NOT_CONFIRMED"
            assert game.triggered == []
            with player_action(confirmed=True):
                assert await telemetry.trigger("v_eject") == "DISCONNECTED"  # past the check; the game sends no frames
        finally:
            await telemetry.stop()

    asyncio.run(run())
