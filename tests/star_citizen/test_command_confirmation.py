"""CommandConfig.confirm: the player is asked before the command runs, every time and whoever starts it."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.interface import CommandConfig
from services.action_origin import player_action, questions_due
from services.command_executor import ActionFailure, CommandExecutor
from tests.star_citizen.test_action_flow import _wingman, quiet_hud  # noqa: F401
from wingmen.wingman import Wingman

ASKS = CommandConfig(name="Wipe", confirm=True, actions=[{"write": "x"}], instant_activation=["wipe it"])
EJECT = CommandConfig(name="Eject", actions=[{"sc_action": {"action_name": "v_eject"}, "keyboard": {"hotkey": "y"}}])


def _executor(monkeypatch, propose=None):
    typed = []
    monkeypatch.setattr("services.command_executor.keyboard.write", lambda text, **_: typed.append(text))
    config = SimpleNamespace(commands=[ASKS, EJECT])
    return CommandExecutor(config, None, "Computer", None, propose=propose), typed


@pytest.mark.parametrize("command", [ASKS, EJECT])
def test_in_the_players_turn_the_question_waits_for_its_end(monkeypatch, command):
    async def run():
        propose = AsyncMock(return_value=True)
        executor, typed = _executor(monkeypatch, propose)
        with player_action(asks=True) as turn:
            _, result = await executor.execute_command(command)
            assert questions_due() == 1
        assert isinstance(result, ActionFailure) and "did not run yet" in result
        assert turn.questions == [command] and not typed
        propose.assert_not_awaited()

    asyncio.run(run())


def test_started_by_a_skill_it_is_asked_at_once(monkeypatch):
    async def run():
        propose = AsyncMock(return_value=True)
        executor, typed = _executor(monkeypatch, propose)
        await executor.execute_command(ASKS)
        with player_action():  # a timer the player set, a button
            await executor.execute_command(ASKS)
        assert propose.await_count == 2 and not typed

    asyncio.run(run())


def test_a_task_that_outlives_the_turn_does_not_lose_its_question(monkeypatch):
    async def run():
        propose = AsyncMock(return_value=True)
        executor, _ = _executor(monkeypatch, propose)

        async def later():
            await asyncio.sleep(0)
            await executor.execute_command(ASKS)

        with player_action(asks=True) as turn:
            task = asyncio.create_task(later())
        await task
        assert not turn.questions
        propose.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize(("answer", "expected"), [("yes", ["x"]), ("no", []), ("what is my fuel", [])])
def test_only_a_yes_runs_it_and_it_is_not_asked_again(monkeypatch, answer, expected):
    async def run():
        executor, typed = _executor(monkeypatch)
        wingman = _wingman(command=ASKS)
        wingman.command_executor = executor
        wingman.propose_action = lambda *args, **kwargs: Wingman.propose_action(wingman, *args, **kwargs)
        with player_action(asks=True) as turn:
            await executor.execute_command(ASKS)
        await Wingman._ask_about(wingman, turn.questions)
        await Wingman.finish_answer(wingman, Wingman.claim_answer(wingman, answer=answer))
        assert typed == expected

    asyncio.run(run())


def test_the_players_request_takes_the_place_of_an_open_question():
    async def run():
        wingman = _wingman()
        assert await Wingman.propose_action(wingman, EJECT, "Skill asks?", "skill")
        assert not await Wingman.propose_action(wingman, ASKS, "Another skill?", "skill")
        assert await Wingman.propose_action(wingman, ASKS, "Really?", requested=True)
        proposal, outcome = Wingman.claim_answer(wingman, answer="yes")
        assert proposal.action.name == "Wipe" and outcome is True

    asyncio.run(run())


def test_the_model_learns_that_nobody_answered():
    async def run():
        wingman = _wingman()
        wingman.settings.sc_telemetry.confirmation_seconds = 0
        wingman.conversation = SimpleNamespace(messages=[])
        assert await Wingman.propose_action(wingman, ASKS, "Really?")
        Wingman._flush_notes(wingman)
        assert "There was no answer" in wingman.conversation.messages[0]["content"]

    asyncio.run(run())
