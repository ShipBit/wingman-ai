"""The way from a game event to a game action: the Wingman asks, the player answers, and only a deliberate answer
runs it. Also what the player hears when an action does not run."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.interface import CommandConfig, StarCitizenAction
from services.action_confirmation import Confirmation
from services.action_origin import player_action, player_initiated
from services.command_executor import ActionFailure, CommandExecutor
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
        command = CommandConfig(name="Keys", actions=[{"write": "x"}])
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
