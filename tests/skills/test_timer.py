"""Timer skill: what set_timer accepts as function arguments."""

import asyncio
from types import SimpleNamespace

from skills.timer.main import Timer


def _timer_skill():
    skill = object.__new__(Timer)
    skill.timers = {}
    skill.wingman = SimpleNamespace(
        player_initiated=lambda: True,
        tools=SimpleNamespace(has=lambda name: name == "remind_me"),
        commands=SimpleNamespace(get=lambda name: None),
    )
    return skill


def _set(skill, arguments):
    return asyncio.run(
        Timer.set_timer(skill, delay=5, function_name="remind_me", function_arguments_json=arguments, is_loop=True)
    )


def test_arguments_as_an_object_set_the_timer():
    skill = _timer_skill()

    result = _set(skill, {"message": "Hello"})

    assert result.startswith("Timer set")
    (timer,) = skill.timers.values()
    assert timer.function_arguments == {"message": "Hello"}


def test_arguments_as_a_json_string_set_the_timer():
    skill = _timer_skill()

    _set(skill, '{"message": "Hello"}')

    (timer,) = skill.timers.values()
    assert timer.function_arguments == {"message": "Hello"}


def test_arguments_that_are_no_object_are_refused():
    skill = _timer_skill()

    assert _set(skill, "not json").startswith("Error")
    assert _set(skill, "[1, 2]").startswith("Error")
    assert skill.timers == {}


def test_a_timer_changed_without_the_player_loses_the_order_for_game_actions():
    skill = _timer_skill()
    _set(skill, {"message": "Hello"})
    (timer,) = skill.timers.values()
    assert timer.authorized

    skill.wingman.player_initiated = lambda: False
    asyncio.run(Timer.change_timer_settings(skill, id=timer.id, delay=9))

    assert timer.delay == 9
    assert not timer.authorized
