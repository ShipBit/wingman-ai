"""Recording a joystick button twice in a row: the second recording gets the button, the first one just ends. It
crashed before, on what the other one had cleared, and took the other one with it."""

import asyncio
from types import MethodType, SimpleNamespace

import pytest

from api.commands import RecordJoystickActionsCommand
from services.command_handler import CommandHandler
from wingman_core import JoystickRecordingReplaced, WingmanCore

BUTTON = {"button": 3, "guid": "g", "name": "Stick"}


@pytest.fixture
def core():
    core = SimpleNamespace(
        _joystick_thread=SimpleNamespace(is_alive=lambda: True), _joystick_recording_event=None,
        _joystick_recording_result=None, _joystick_recording_active=False, _joystick_recording_held=[], key_events={},
    )
    for name in ("record_joystick_action", "cancel_joystick_recording"):
        setattr(core, name, MethodType(getattr(WingmanCore, name), core))
    return core


def press(core):
    assert core._joystick_recording_active
    core._joystick_recording_result = BUTTON
    core._joystick_recording_event.set()


def test_the_second_recording_gets_the_button(core):
    async def twice():
        first = asyncio.create_task(core.record_joystick_action())
        await asyncio.sleep(0.02)
        second = asyncio.create_task(core.record_joystick_action())
        await asyncio.sleep(0.05)
        with pytest.raises(JoystickRecordingReplaced):
            await first
        press(core)
        return await second

    assert asyncio.run(twice()) == BUTTON
    assert core._joystick_recording_event is None and not core._joystick_recording_active


def test_a_cancelled_recording_brings_nothing(core):
    async def cancelled():
        recording = asyncio.create_task(core.record_joystick_action())
        await asyncio.sleep(0.02)
        core.cancel_joystick_recording()
        return await recording

    assert asyncio.run(cancelled()) is None


def test_the_replaced_recording_does_not_stop_the_new_one(core):
    stopped = []

    async def handle_stop_recording(_command, _websocket):
        stopped.append(list(handler.recorded_keys))

    async def print_async(*_, **__):
        pass

    handler = CommandHandler.__new__(CommandHandler)
    handler.core, handler.source_name, handler.printr = core, "test", SimpleNamespace(print_async=print_async)
    handler.handle_stop_recording = handle_stop_recording

    async def twice():
        command = RecordJoystickActionsCommand()
        first = asyncio.create_task(handler.handle_record_joystick_actions(command, None))
        await asyncio.sleep(0.02)
        second = asyncio.create_task(handler.handle_record_joystick_actions(command, None))
        await asyncio.sleep(0.05)
        await first
        assert stopped == []
        press(core)
        await second

    asyncio.run(twice())
    assert stopped == [[BUTTON]]
