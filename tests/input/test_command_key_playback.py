"""Command actions recorded before 3.2.12 must press exactly the same keys as
before. Only combinations with a flag per key (`keys`) play the new way."""

import asyncio

import pytest

import services.command_executor as executor_module
from api.interface import CommandActionConfig, CommandConfig, CommandKeyboardConfig, KeyStroke
from services.command_executor import CommandExecutor


class FakeKeyboard:
    def __init__(self):
        self.calls = []

    def direct_event(self, code, event_type):
        self.calls.append(("direct_event", code, event_type))

    def press(self, code):
        self.calls.append(("press", code))

    def release(self, code):
        self.calls.append(("release", code))

    def send(self, code, press, release):
        self.calls.append(("send", code, press, release))


@pytest.fixture
def keyboard(monkeypatch):
    fake = FakeKeyboard()
    monkeypatch.setattr(executor_module, "keyboard", fake)
    monkeypatch.setattr(executor_module.time, "sleep", lambda _s: None)
    return fake


def play(**keyboard_config):
    executor = CommandExecutor(
        config=None, audio_library=None, wingman_name="Computer", on_reset_history=None
    )
    command = CommandConfig(
        name="Test",
        actions=[CommandActionConfig(keyboard=CommandKeyboardConfig(**keyboard_config))],
    )
    from services.action_origin import player_action
    with player_action():
        asyncio.run(executor.execute_action(command))


# What 3.2.11 did with these actions, call for call.
OLD_ACTIONS = [
    (
        {"hotkey": "end", "hotkey_codes": [79], "hotkey_extended": True},
        [("direct_event", 79, 1), ("direct_event", 79, 3)],
    ),
    (
        {"hotkey": "left windows+s", "hotkey_codes": [91, 31], "hotkey_extended": True},
        [("press", [91, 31]), ("release", [91, 31])],
    ),
    (
        {"hotkey": "ctrl+c", "hotkey_codes": [29, 46], "hotkey_extended": False},
        [("press", [29, 46]), ("release", [29, 46])],
    ),
    (
        {"hotkey": "num 8", "hotkey_codes": [72]},
        [("press", "num 8"), ("release", "num 8")],
    ),
    (
        {"hotkey": "shift", "hotkey_codes": [42], "press": True},
        [("direct_event", 42, 0)],
    ),
    (
        {"hotkey": "ctrl+x", "hotkey_codes": [29, 45], "release": True},
        [("send", [29, 45], None, True)],
    ),
    ({"hotkey": "f5"}, [("press", "f5"), ("release", "f5")]),
]


@pytest.mark.parametrize("config,calls", OLD_ACTIONS)
def test_old_actions_play_as_before(keyboard, config, calls):
    play(**config)
    assert keyboard.calls == calls


def strokes(*keys):
    return [KeyStroke(scan_code=c, extended=e, name=n) for c, e, n in keys]


def test_a_combination_with_flags_keeps_right_ctrl(keyboard):
    play(
        hotkey="right ctrl+up",
        hotkey_codes=[29, 72],
        keys=strokes((29, True, "right ctrl"), (72, True, "up")),
    )
    assert keyboard.calls == [
        ("direct_event", 29, 1),
        ("direct_event", 72, 1),
        ("direct_event", 72, 3),
        ("direct_event", 29, 3),
    ]


def test_a_mixed_combination_presses_each_key_with_its_flag(keyboard):
    play(
        hotkey="right ctrl+f1",
        hotkey_codes=[29, 59],
        keys=strokes((29, True, "right ctrl"), (59, False, "f1")),
        press=True,
    )
    assert keyboard.calls == [("direct_event", 29, 1), ("direct_event", 59, 0)]


def test_a_numpad_combination_keeps_the_old_way(keyboard):
    play(
        hotkey="ctrl+num 8",
        hotkey_codes=[29, 72],
        keys=strokes((29, False, "ctrl"), (72, False, "num 8")),
    )
    assert keyboard.calls == [("press", "ctrl+num 8"), ("release", "ctrl+num 8")]


@pytest.mark.parametrize(
    ("result", "keys_pressed"),
    [
        ("OK", False),  # the game did it: the key would act twice
        ("NOT_ALLOWED", True),  # game actions off: the key, as before
        ("PLAYER_REQUIRED", True),  # started by a skill, not the player: only the key
        ("DISCONNECTED", True),
        ("UNKNOWN_ACTION", True),  # gone in a patch
        ("UNAVAILABLE", True),
        ("UNAUTHENTICATED", True),
    ],
)
def test_a_key_next_to_a_star_citizen_action_is_its_fallback(keyboard, monkeypatch, result, keys_pressed):
    from services.action_origin import player_action
    from services.sc_telemetry.service import ScTelemetryService

    async def trigger(self, name, hold_ms=None):
        return result

    monkeypatch.setattr(ScTelemetryService, "trigger", trigger)
    executor = CommandExecutor(config=None, audio_library=None, wingman_name="Computer", on_reset_history=None)
    command = CommandConfig(
        name="Lights",
        actions=[{"sc_action": {"action_name": "v_lights"}, "keyboard": {"hotkey": "l"}}],
    )
    with player_action():
        asyncio.run(executor.execute_action(command))
    assert bool(keyboard.calls) is keys_pressed


@pytest.mark.parametrize("result", ["RATE_LIMITED", "FILTERED", "MAP_INACTIVE", "DEADLINE_EXCEEDED"])
def test_no_key_when_the_game_said_no_on_purpose(keyboard, monkeypatch, result):
    """On foot, `i` opens the inventory instead of switching the thrusters; too fast, it switches twice."""
    from services.action_origin import player_action
    from services.command_executor import ActionRejected
    from services.sc_telemetry.service import ScTelemetryService

    async def trigger(self, name, hold_ms=None):
        return result

    monkeypatch.setattr(ScTelemetryService, "trigger", trigger)
    executor = CommandExecutor(config=None, audio_library=None, wingman_name="Computer", on_reset_history=None)
    command = CommandConfig(
        name="Thrusters",
        actions=[{"sc_action": {"action_name": "v_power_toggle_thrusters"}, "keyboard": {"hotkey": "i"}}],
    )
    with player_action(), pytest.raises(ActionRejected):
        asyncio.run(executor.execute_action(command))
    assert keyboard.calls == []


def test_without_the_player_keys_run_and_game_actions_do_not(keyboard, monkeypatch):
    """A skill may start a command by itself, as before 3.3. Only what goes through the game's SDK needs the player."""
    from services.command_executor import ActionRejected
    from services.sc_telemetry.service import ScTelemetryService

    service = ScTelemetryService()
    monkeypatch.setattr(service, "actions_allowed", True, raising=False)
    asked = []

    async def propose(command):
        asked.append(command.name)
        return True

    executor = CommandExecutor(
        config=None, audio_library=None, wingman_name="Computer", on_reset_history=None, propose=propose
    )
    game = {"action_name": "v_lights"}
    asyncio.run(executor.execute_action(CommandConfig(name="Key", actions=[{"keyboard": {"hotkey": "l"}}])))
    assert keyboard.calls
    keyboard.calls.clear()
    both = CommandConfig(name="Both", actions=[{"sc_action": game, "keyboard": {"hotkey": "l"}}])
    asyncio.run(executor.execute_action(both))
    assert keyboard.calls and not asked
    keyboard.calls.clear()
    mixed = CommandConfig(name="Mixed", actions=[{"keyboard": {"hotkey": "l"}}, {"sc_action": game}])
    with pytest.raises(ActionRejected):
        asyncio.run(executor.execute_action(mixed))
    assert asked == ["Mixed"] and not keyboard.calls


def test_a_macro_mixes_star_citizen_actions_and_keys(keyboard, monkeypatch):
    from services.action_origin import player_action
    from services.sc_telemetry.service import ScTelemetryService

    sent = []

    async def trigger(self, name, hold_ms=None):
        sent.append(name)
        return "OK"

    monkeypatch.setattr(ScTelemetryService, "trigger", trigger)
    executor = CommandExecutor(config=None, audio_library=None, wingman_name="Computer", on_reset_history=None)
    command = CommandConfig(
        name="Launch",
        actions=[
            {"keyboard": {"hotkey": "alt+n"}},
            {"sc_action": {"action_name": "v_power_toggle"}, "keyboard": {"hotkey": "u"}},
            {"sc_action": {"action_name": "v_lights"}},
        ],
    )
    with player_action():
        asyncio.run(executor.execute_action(command))
    assert sent == ["v_power_toggle", "v_lights"]
    assert keyboard.calls == [("press", "alt+n"), ("release", "alt+n")]


@pytest.mark.parametrize(("result", "clicked"), [("OK", False), ("DISCONNECTED", True), ("MAP_INACTIVE", False)])
def test_a_mouse_input_next_to_a_star_citizen_action_is_its_fallback_too(keyboard, monkeypatch, result, clicked):
    from services.action_origin import player_action
    from services.command_executor import ActionRejected
    from services.sc_telemetry.service import ScTelemetryService

    clicks = []

    class FakeMouse:
        def click(self, button):
            clicks.append(button)

    async def trigger(self, name, hold_ms=None):
        return result

    monkeypatch.setattr(ScTelemetryService, "trigger", trigger)
    monkeypatch.setattr(executor_module, "mouse", FakeMouse())
    executor = CommandExecutor(config=None, audio_library=None, wingman_name="Computer", on_reset_history=None)
    command = CommandConfig(
        name="Fire",
        actions=[{"sc_action": {"action_name": "v_attack1"}, "mouse": {"button": "left"}}],
    )
    with player_action():
        if result == "MAP_INACTIVE":
            with pytest.raises(ActionRejected):
                asyncio.run(executor.execute_action(command))
        else:
            asyncio.run(executor.execute_action(command))
    assert bool(clicks) is clicked


ALT_GR_R = [
    {"sc_action": {"action_name": "v_flightready"}, "keyboard": {"hotkey": "alt gr", "press": True}},
    {"wait": 0.5},
    {"keyboard": {"hotkey": "r", "hold": 0.1}},
    {"wait": 0.1},
    {"keyboard": {"hotkey": "alt gr", "release": True}},
]
ALT_GR_R_PRESSED = [("send", "alt gr", True, None), ("press", "r"), ("release", "r"), ("send", "alt gr", None, True)]


def _run_with_game_result(monkeypatch, result, actions):
    from services.action_origin import player_action
    from services.sc_telemetry.service import ScTelemetryService

    async def trigger(self, name, hold_ms=None):
        return result

    monkeypatch.setattr(ScTelemetryService, "trigger", trigger)
    executor = CommandExecutor(config=None, audio_library=None, wingman_name="Computer", on_reset_history=None)
    with player_action():
        return asyncio.run(executor.execute_command(CommandConfig(name="Flight Ready", actions=actions)))[1]


@pytest.mark.parametrize(
    ("result", "pressed"),
    [
        ("OK", []),
        ("NOT_ALLOWED", ALT_GR_R_PRESSED),
        ("DISCONNECTED", ALT_GR_R_PRESSED),
        ("FILTERED", []),  # refused before the first key: Alt Gr must not stay down
    ],
)
def test_a_combination_pressed_step_by_step_is_the_fallback_as_a_whole(keyboard, monkeypatch, result, pressed):
    _run_with_game_result(monkeypatch, result, ALT_GR_R)
    assert keyboard.calls == pressed


def test_flight_ready_by_key_is_as_certain_as_by_the_game(keyboard, monkeypatch):
    """Its key is no toggle, so the model is not told that the result is unknown."""
    from services.command_executor import KeyFallback

    assert _run_with_game_result(monkeypatch, "NOT_ALLOWED", ALT_GR_R) == "OK"
    lights = [{"sc_action": {"action_name": "v_lights_on"}, "keyboard": {"hotkey": "l"}}]
    assert isinstance(_run_with_game_result(monkeypatch, "NOT_ALLOWED", lights), KeyFallback)


def test_steps_after_the_combination_still_run(keyboard, monkeypatch):
    _run_with_game_result(monkeypatch, "OK", [*ALT_GR_R, {"keyboard": {"hotkey": "x"}}])
    assert keyboard.calls == [("press", "x"), ("release", "x")]


@pytest.mark.parametrize(
    "steps",
    [
        [{"keyboard": {"hotkey": "x"}}],  # the key never comes up again
        [{"sc_action": {"action_name": "v_lights"}}, {"keyboard": {"hotkey": "alt gr", "release": True}}],
    ],
)
def test_only_a_plain_combination_is_skipped(keyboard, monkeypatch, steps):
    """Anything else runs as it did: the step's own key is the fallback, the next steps are steps."""
    _run_with_game_result(monkeypatch, "OK", [ALT_GR_R[0], *steps])
    assert keyboard.calls
