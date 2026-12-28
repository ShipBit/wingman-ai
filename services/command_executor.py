"""Command and action execution service.

Handles instant-activation matching, command dispatch, and the
keyboard/mouse/joystick/audio action dispatcher extracted from Wingman.
"""

import random
import time
import traceback
from typing import Callable, Optional

import keyboard.keyboard as keyboard
import mouse.mouse as mouse

from api.enums import LogType
from api.interface import CommandConfig, CommandKeyboardConfig, WingmanConfig
from services.audio_library import AudioLibrary
from services.name_match import without_name, words_of
from services.printr import Printr
from services import trials

printr = Printr()


POWER_CUTS = frozenset({"v_power_set_off", "v_power_set_thrusters_off"})
"""Game actions that are not sent to a ship in the air: a hovering ship without power falls. A sequence of several
steps sends them only to a ship on the ground, because nobody watches each step. A command of its own may also cut
power in space, where a ship goes dark and drifts, but not above a planet."""
INPUT_FALLBACK = frozenset(
    {"NOT_ALLOWED", "PLAYER_REQUIRED", "DISCONNECTED", "UNKNOWN_ACTION", "UNAVAILABLE", "UNAUTHENTICATED"}
)
"""Results of a Star Citizen action after which the key or mouse input of the same step runs instead: the game could
not be asked at all (game actions off, no connection, the passphrase refused, gone in a patch), or the command was
started by a skill, not by the player, and only its keys may run. Not after the game said no on purpose (too fast, a
menu, on foot) or did not answer in time (it may have acted): a key or click would then act twice or do something
else, like open the inventory on foot."""


def _command_has_effective_actions(command: CommandConfig) -> bool:
    """True if the command has at least one action the LLM can meaningfully trigger."""
    if command.is_system_command:
        return True
    if not command.actions:
        return False
    for action in command.actions:
        if not action:
            continue
        if (
            action.sc_action is not None
            or action.keyboard is not None
            or action.mouse is not None
            or action.joystick is not None
            or action.audio is not None
            or action.write is not None
            or action.wait is not None
            or action.skill_action is not None
        ):
            return True
    return False


def _needs_game_actions(command: CommandConfig) -> bool:
    """True if a step is a Star Citizen action without a key or click to fall back on. Such a command only runs
    with game actions allowed, see execute_action."""
    return any(
        action and action.sc_action is not None and action.keyboard is None and action.mouse is None
        for action in command.actions or []
    )


def needs_confirmation(command: CommandConfig) -> bool:
    """The player is asked before this command, every time: they want it so, or a game action in it is final."""
    from services.sc_telemetry.service import ASK_FIRST

    return bool(command.confirm) or any(
        action and action.sc_action is not None and action.sc_action.action_name in ASK_FIRST
        for action in command.actions or []
    )


def _plays_by_strokes(config: CommandKeyboardConfig) -> bool:
    """A combination recorded since 3.2.12 carries an extended flag per key
    and is played key by key with it, so Right Ctrl stays Right Ctrl. A single
    key and everything recorded before keep the old way exactly. Numpad keys
    and keys known only by name (negative codes) also keep it."""
    keys = config.keys
    if not keys or len(keys) < 2:
        return False
    return all(
        key.scan_code is not None and key.scan_code > 0 and not key.name.startswith("num ")
        for key in keys
    )


def reports_more(command: CommandConfig | None) -> bool:
    """Whether the result of a command says more than that it ran."""
    return bool(command) and bool(
        command.additional_context or any(action and action.skill_action for action in command.actions or [])
    )


def _is_input(action) -> bool:
    """Whether a step does something. A pause does not, nor does letting go of a key held since an earlier step."""
    key = action.keyboard
    return bool(
        action.sc_action or action.mouse or action.write or action.audio or action.skill_action
        or (key and (key.press or key.press == key.release))
    )


def _held_for(action) -> float:
    """Seconds a step takes."""
    seconds = action.wait or 0.0
    if action.keyboard and action.keyboard.press == action.keyboard.release:
        seconds += action.keyboard.hold or 0.1
    if action.mouse:
        seconds += action.mouse.hold or 0.0
    return seconds


def seconds_until_last_input(command: CommandConfig | None) -> float:
    """How long a command runs before its last step begins. Until then it can still fail: the landing sequence cuts
    the ship's power 19 s in, and the game refuses that to a ship that has not touched down."""
    actions = [action for action in (command.actions if command else None) or [] if action]
    last = max((i for i, action in enumerate(actions) if _is_input(action)), default=0)
    return sum(_held_for(action) for action in actions[:last])


def _play_strokes(config: CommandKeyboardConfig, on_down: Callable[[], None]) -> None:
    keys = config.keys

    def down():
        for key in keys:
            keyboard.direct_event(key.scan_code, 0 + int(key.extended))

    def up():
        for key in reversed(keys):
            keyboard.direct_event(key.scan_code, 2 + int(key.extended))

    if config.press == config.release:
        down()
        on_down()
        time.sleep(config.hold or 0.1)
        up()
    elif config.press:
        down()
    else:
        up()


SAY_FIELD = {
    "type": "string",
    "description": (
        "What you say to the user once the command has worked: one short sentence, in character, in the "
        "language you answer in. It is spoken only if the command worked, so do not write it anywhere else."
    ),
}
"""The confirmation of a command, see services/held_sentence.py."""


class ActionFailure(str):
    """A tool result that must never produce an executed history entry. `reason`: why, in plain words, when known."""

    reason = ""

    def __new__(cls, text: str, reason: str = ""):
        failure = super().__new__(cls, text)
        failure.reason = reason
        return failure


class KeyFallback(str):
    """The tool result of a command that names a state but was done with its key, because the game could not be
    asked. The key may only toggle, so the model is told not to claim the state. The history carries this text
    instead of "OK"."""


KEY_FALLBACK_NOTE = (
    "Sent as a key press, not as the game's own action. The key may only toggle, so whether it is on or off now "
    "is not known: say that it was switched, not which state it is in."
)


class ActionRejected(Exception):
    """End the action sequence without reporting success. `status` says why: a game status
    (TriggerGameActionStatus or gRPC), PLAYER_REQUIRED, or PROPOSED when the player was asked instead."""

    def __init__(self, message: str, status: str = ""):
        super().__init__(message)
        self.status = status


class CommandExecutor:
    """Focused service for command lookup, instant activation, and action dispatch."""

    def __init__(
        self,
        config: WingmanConfig,
        audio_library: AudioLibrary,
        wingman_name: str,
        on_reset_history,  # async callable: reset_conversation_history
        on_add_forced_commands=None,  # async callable: add_forced_assistant_command_calls
        on_execute_skill_action=None,  # async (skill_name, function_name, parameters) -> (func_resp, instant_resp)
        propose=None,
        on_refused=None,  # async (label, status) -> the line that says why it did not run
    ):
        self.config = config
        self.audio_library = audio_library
        self.wingman_name = wingman_name
        self.on_reset_history = on_reset_history
        self.propose = propose
        self.on_refused = on_refused
        self.on_add_forced_commands = on_add_forced_commands
        self.on_execute_skill_action = on_execute_skill_action

    # ───────────────── Command lookup ─────────────────────────── #

    def get_command(self, command_name: str) -> CommandConfig | None:
        if self.config.commands is None:
            return None
        command = next(
            (item for item in self.config.commands if item.name == command_name),
            None,
        )
        return command

    def select_instant_command_response(self, command: CommandConfig) -> str | None:
        command_responses = command.responses
        if (command_responses is None) or (len(command_responses) == 0):
            return None
        return random.choice(command_responses)

    # ───────────────── Instant activation ─────────────────────── #

    async def try_instant_activation(self, transcript: str) -> tuple[str, bool]:
        result = await self._execute_instant_activation_command(transcript)
        if result:
            commands, instant_responses, results = result
            if commands and self.on_add_forced_commands is not None:
                await self.on_add_forced_commands(commands, results)
            # execute_command already folds the skill_action instant_response (or the command's
            # static response) into its returned instant_response, so use that here. This lets a
            # @command_action's spoken result play on instant activation (no LLM roundtrip).
            responses = [r for r in instant_responses if r]
            if responses:
                responses = list(dict.fromkeys(responses))
                responses = [
                    r if r.endswith((".", "!", "?")) else r + "."
                    for r in responses
                ]
                return " ".join(responses), True

            return None, True

        return None, False

    async def _execute_instant_activation_command(
        self, transcript: str
    ) -> tuple[list[CommandConfig], list[str], dict[str, str]] | None:
        if not self.config.commands:
            return None
        try:
            commands_by_phrase: dict[tuple[str, ...], list[CommandConfig]] = {}
            for command in self.config.commands:
                for phrase in command.instant_activation or []:
                    key = tuple(words_of(phrase))
                    if not key:
                        continue
                    # "Lower landing gear" and "lower landing gear." are one
                    # phrase, and a command copied into the list twice is one
                    # command. Both used to fire it twice, and a toggle fired
                    # twice ends where it started.
                    listed = commands_by_phrase.setdefault(key, [])
                    if all(other.name != command.name for other in listed):
                        listed.append(command)

            # Compared word by word: the speech model adds punctuation and
            # capitals, and with voice activation the sentence opens with the
            # wingman's name. Neither is part of the phrase.
            words = words_of(transcript)
            phrase = next(
                (
                    candidate
                    for candidate in (tuple(words), tuple(without_name(words, self.wingman_name)))
                    if candidate in commands_by_phrase
                ),
                None,
            )

            if not phrase:
                return None

            commands = commands_by_phrase[phrase]
            instant_responses = []
            completed = []
            results = {}
            for command in commands:
                instant_resp, _func_resp = await self.execute_command(command, True)
                if not isinstance(_func_resp, ActionFailure):
                    completed.append(command)
                if isinstance(_func_resp, KeyFallback):
                    results[command.name] = _func_resp
                instant_responses.append(instant_resp)

            return completed, instant_responses, results
        except Exception as e:
            await printr.print_async(
                f"Error during instant activation in Wingman '{self.wingman_name}': {str(e)}",
                color=LogType.ERROR,
            )
            printr.print(traceback.format_exc(), color=LogType.ERROR, server_only=True)
            return None

    # ───────────────── Command execution ──────────────────────── #

    async def execute_command(
        self, command: CommandConfig, is_instant=False, on_safe: Optional[Callable[[], None]] = None
    ) -> tuple[str | None, str]:
        """`on_safe` is called when the command ran without an error so far and only has a key to hold or let go or a
        pause to wait for (services/held_sentence.py). It can come more than once, and not after a key fallback."""
        if not command:
            return None, ActionFailure("Command not found", "there is no such command")

        try:
            skill_results: list[tuple[str, str]] = []
            by_key = False
            if len(command.actions or []) == 0:
                await printr.print_async(
                    f"No actions found for command: {command.name}",
                    color=LogType.WARNING,
                )
            else:
                skill_results, by_key = await self._play(command, on_safe)
                await printr.print_async(
                    f"Executed {'instant' if is_instant else 'AI'} command: {command.name}",
                    color=LogType.COMMAND,
                )

            if command.name == "ResetConversationHistory":
                await self.on_reset_history()
                await printr.print_async(
                    f"Executed command: {command.name}", color=LogType.COMMAND
                )

            skill_func_responses = [f for f, _ in skill_results if f]
            skill_instant_responses = [i for _, i in skill_results if i]

            instant_response = (
                " ".join(skill_instant_responses)
                if skill_instant_responses
                else self.select_instant_command_response(command)
            )
            function_response = (
                "\n".join(skill_func_responses)
                if skill_func_responses
                else (command.additional_context or "OK")
            )
            if by_key:
                function_response = KeyFallback(f"{function_response} {KEY_FALLBACK_NOTE}")
            return instant_response, function_response
        except ActionRejected as error:
            from services.action_speech import reason_for

            if error.status == "PROPOSED":
                printr.print(f"{command.name}: {error}", server_only=True)
                return None, ActionFailure(
                    "It did not run yet: the user is asked to confirm it right after this. Do not mention it."
                )
            await printr.print_async(str(error), color=LogType.WARNING)
            # Never a raw status in the speakers: a model call words it (instant_response stays empty), and on
            # instant activation, where no model answers, the Wingman says it in character.
            spoken = None
            if is_instant and self.on_refused and error.status:
                spoken = await self.on_refused(command.name, error.status)
            reason = reason_for(error.status) if error.status else str(error)
            return spoken, ActionFailure(f"It did not run: {reason}.", reason)
        except Exception as e:
            await printr.print_async(
                f"Error executing command '{command.name}' for Wingman '{self.wingman_name}': {str(e)}",
                color=LogType.ERROR,
            )
            printr.print(traceback.format_exc(), color=LogType.ERROR, server_only=True)
            return None, ActionFailure("ERROR DURING PROCESSING")

    # ───────────────── Tool definition ───────────────────────── #

    def eligible_commands(self) -> list[CommandConfig]:
        """The commands a model may pick from.

        A force-instant command is the user saying "only on that exact phrase"
        and must never be chosen by meaning; one without effective actions has
        nothing to trigger, and one that needs Star Citizen's game actions
        could only be refused while they are switched off. Shared with the
        System One path so the two can never be offered different lists.
        """
        if not self.config.commands:
            return []
        from services.sc_telemetry.service import ScTelemetryService

        game_actions = ScTelemetryService().actions_possible
        return [
            command
            for command in self.config.commands
            if (not command.force_instant_activation)
            and _command_has_effective_actions(command)
            and (game_actions or not _needs_game_actions(command))
        ]

    def get_tool_definition(self) -> dict | None:
        """Return the OpenAI-style execute_command tool definition, or None if no
        eligible commands are configured.

        Descriptions ride along in the parameter text, because an OpenAI tool
        schema has nowhere to put one per enum value. Measured 2026-09-20 on
        152 spoken transcripts against the shipped Star Citizen config, they
        took gpt-4.1-mini from 0.884 to 0.952 and cut the sentences it fired a
        command on that asked for none from nine to six.

        Only the commands that have one are listed. A config where nobody
        wrote any — every command a user recorded themselves — produces
        exactly the schema it did before.
        """
        eligible = self.eligible_commands()
        if not eligible:
            return None

        described = [
            f"- {command.name}: {' '.join(command.description.split())}"
            for command in eligible
            if command.description and command.description.strip()
        ]
        parameter_description = "The name of the command to execute"
        if described:
            parameter_description += ". What each one does:\n" + "\n".join(described)

        return {
            "type": "function",
            "function": {
                "name": "execute_command",
                # Measured 2026-10-15 on sentences from a real session ("we are
                # headed back to MicroTech", "throw it in the loadout"): with
                # the system prompt's ACTIONS rules the default model fired a
                # command on 0 of 27 such sentences instead of 3, gpt-4.1-mini
                # on 9 instead of 13, and every real order still went through.
                # The last sentence, measured 2026-12-21 on gpt-4.1-mini with the
                # Star Citizen commands that name a state: "Power down the ship"
                # ran Main Power Off alone in 8 of 8 turns instead of 3 of 8 (the
                # others added Shields, Thrusters and Weapons Off), and "Shields
                # up, weapons hot" still ran both in 16 of 16.
                "description": (
                    "Presses the keys of one of the commands below. Only when the user "
                    "asks for this action now, never for a plan, a destination or "
                    "something already done. One command per request, unless the "
                    "user names several things to do."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command_name": {
                            "type": "string",
                            "description": parameter_description,
                            "enum": [command.name for command in eligible],
                        },
                        **({} if trials.off(trials.SAY) else {"say": SAY_FIELD}),
                    },
                    "required": ["command_name"] if trials.off(trials.SAY) else ["command_name", "say"],
                },
            },
        }

    # ───────────────── Action dispatch ────────────────────────── #

    async def execute_action(self, command: CommandConfig) -> list[tuple[str, str]]:
        return (await self._play(command))[0]

    async def _play(
        self, command: CommandConfig, on_safe: Optional[Callable[[], None]] = None
    ) -> tuple[list[tuple[str, str]], bool]:
        """Runs the steps. Returns what skill actions answered, and whether a step that sets a state in the game
        was done with its key instead (KeyFallback)."""
        if not command or not command.actions:
            return [], False

        from services.action_origin import ask_after_turn, player_confirmed, player_initiated

        # CIG's SDK terms: the player controls each action. Only game actions are bound by them; keys, clicks and
        # everything else run whoever starts the command, also as the fallback of a game action (INPUT_FALLBACK).
        unasked = needs_confirmation(command) and not player_confirmed()
        if unasked or not player_initiated() and _needs_game_actions(command):
            if ask_after_turn(command):
                raise ActionRejected("Waiting for player confirmation.", "PROPOSED")
            if self.propose and await self.propose(command):
                raise ActionRejected("Waiting for player confirmation.", "PROPOSED")
            raise ActionRejected(
                "This command needs a deliberate player request.", "NOT_CONFIRMED" if unasked else "PLAYER_REQUIRED"
            )
        collected: list[tuple[str, str]] = []
        by_key = False

        def contains_numpad_key(hotkey: str) -> bool:
            if not hotkey:
                return False
            tokens = hotkey.lower().split("+")
            return any(token.startswith("num ") for token in tokens)

        last_input = max((i for i, a in enumerate(command.actions) if a and _is_input(a)), default=-1)

        for index, action in enumerate(command.actions):
            use_inputs = True
            # What this step still does after its key, after its mouse button, and after both.
            after_mouse = bool(action.write or action.audio or action.skill_action)
            after_key = bool(action.mouse) or after_mouse
            at_the_end = bool(action.audio or action.skill_action)

            def safe(more_to_come: bool, last=index == last_input):
                if last and on_safe and not more_to_come and not by_key:
                    on_safe()

            if action.sc_action:
                from services.sc_telemetry.service import ScTelemetryService
                if action.sc_action.action_name in POWER_CUTS:
                    state = ScTelemetryService().state() or {}
                    ship = state.get("vehicle")
                    over_planet = bool((state.get("derived") or {}).get("in_planet_frame"))
                    if ship is not None and not ship["landed"] and (len(command.actions) > 1 or over_planet):
                        raise ActionRejected("The ship is not on the ground.", "NOT_LANDED")
                result = await ScTelemetryService().trigger(action.sc_action.action_name, action.sc_action.hold_ms)
                if result == "OK":
                    # A key or mouse input in the same step is the fallback for when the game cannot be asked;
                    # it would act twice.
                    use_inputs = False
                elif (action.keyboard or action.mouse) and result in INPUT_FALLBACK:
                    printr.print(
                        f"Command '{command.name}': {action.sc_action.action_name} not sent through the game ({result}), "
                        "using its fallback input instead.",
                        server_only=True,
                    )
                    # An action that toggles says so in the command's name. One that sets a state does not.
                    by_key = by_key or "toggle" not in action.sc_action.action_name
                else:
                    raise ActionRejected(f"Star Citizen refused {action.sc_action.action_name}: {result}", result)
            if not use_inputs:
                pass
            elif action.keyboard and _plays_by_strokes(action.keyboard):
                _play_strokes(action.keyboard, lambda: safe(after_key))
            elif action.keyboard:
                if action.keyboard.hotkey_codes and not contains_numpad_key(
                    action.keyboard.hotkey
                ):
                    code = action.keyboard.hotkey_codes
                else:
                    code = action.keyboard.hotkey

                if action.keyboard.press == action.keyboard.release:
                    hold = action.keyboard.hold or 0.1
                    if (
                        action.keyboard.hotkey_codes
                        and len(action.keyboard.hotkey_codes) == 1
                        and not contains_numpad_key(action.keyboard.hotkey)
                    ):
                        keyboard.direct_event(
                            action.keyboard.hotkey_codes[0],
                            0 + (1 if action.keyboard.hotkey_extended else 0),
                        )
                        safe(after_key)
                        time.sleep(hold)
                        keyboard.direct_event(
                            action.keyboard.hotkey_codes[0],
                            2 + (1 if action.keyboard.hotkey_extended else 0),
                        )
                    else:
                        keyboard.press(code)
                        safe(after_key)
                        time.sleep(hold)
                        keyboard.release(code)
                else:
                    if (
                        action.keyboard.hotkey_codes
                        and len(action.keyboard.hotkey_codes) == 1
                        and not contains_numpad_key(action.keyboard.hotkey)
                    ):
                        keyboard.direct_event(
                            action.keyboard.hotkey_codes[0],
                            (0 if action.keyboard.press else 2)
                            + (1 if action.keyboard.hotkey_extended else 0),
                        )
                    else:
                        keyboard.send(
                            code,
                            action.keyboard.press,
                            action.keyboard.release,
                        )

            if action.mouse and use_inputs:
                # On Linux the mouse library needs root: it raises
                # ImportError on first use. A setup problem, told to the
                # user outside the except so it is not reported as a bug.
                mouse_denied = False
                try:
                    if action.mouse.move_to:
                        x, y = action.mouse.move_to
                        mouse.move(x, y)

                    if action.mouse.move:
                        x, y = action.mouse.move
                        mouse.move(x, y, absolute=False, duration=0.5)

                    if action.mouse.scroll:
                        mouse.wheel(action.mouse.scroll)

                    if action.mouse.button:
                        if action.mouse.hold:
                            mouse.press(button=action.mouse.button)
                            safe(after_mouse)
                            time.sleep(action.mouse.hold)
                            mouse.release(button=action.mouse.button)
                        else:
                            mouse.click(button=action.mouse.button)
                except ImportError:
                    mouse_denied = True
                if mouse_denied:
                    raise ActionRejected(
                        f"Command '{command.name}' of wingman '{self.wingman_name}' could not use the mouse: "
                        "mouse actions on Linux need root or uinput access."
                    )

            if action.write:
                keyboard.write(action.write)

            safe(at_the_end)
            if action.wait:
                time.sleep(action.wait)

            if action.audio:
                await self.audio_library.handle_action(
                    action.audio, self.config.sound.volume
                )

            if action.skill_action and self.on_execute_skill_action:
                func_resp, instant_resp = await self.on_execute_skill_action(
                    action.skill_action.skill_name,
                    action.skill_action.function_name,
                    action.skill_action.parameters or {},
                )
                collected.append((func_resp, instant_resp))

        return collected, by_key
