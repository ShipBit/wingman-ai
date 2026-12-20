"""Command and action execution service.

Handles instant-activation matching, command dispatch, and the
keyboard/mouse/joystick/audio action dispatcher extracted from Wingman.
"""

import random
import time
import traceback

import keyboard.keyboard as keyboard
import mouse.mouse as mouse

from api.enums import LogType
from api.interface import CommandConfig, CommandKeyboardConfig, WingmanConfig
from services.audio_library import AudioLibrary
from services.name_match import without_name, words_of
from services.printr import Printr

printr = Printr()


POWER_CUTS = frozenset({"v_power_set_off", "v_power_set_thrusters_off"})
"""Game actions a sequence of several steps sends only to a ship that is on the ground: nobody watches each step,
and a hovering ship without power falls."""
INPUT_FALLBACK = frozenset({"NOT_ALLOWED", "DISCONNECTED", "UNKNOWN_ACTION", "UNAVAILABLE", "UNAUTHENTICATED"})
"""Results of a Star Citizen action after which the key or mouse input of the same step runs instead: the game could
not be asked at all (game actions off, no connection, the passphrase refused, gone in a patch). Not after the game said no
on purpose (too fast, a menu, on foot, the player must start it) or did not answer in time (it may have acted): a
key or click would then act twice or do something else, like open the inventory on foot."""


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


def _play_strokes(config: CommandKeyboardConfig) -> None:
    keys = config.keys

    def down():
        for key in keys:
            keyboard.direct_event(key.scan_code, 0 + int(key.extended))

    def up():
        for key in reversed(keys):
            keyboard.direct_event(key.scan_code, 2 + int(key.extended))

    if config.press == config.release:
        down()
        time.sleep(config.hold or 0.1)
        up()
    elif config.press:
        down()
    else:
        up()


class ActionFailure(str):
    """A tool result that must never produce an executed history entry."""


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
            commands, instant_responses = result
            if commands and self.on_add_forced_commands is not None:
                await self.on_add_forced_commands(commands)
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
    ) -> tuple[list[CommandConfig], list[str]] | None:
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
            for command in commands:
                instant_resp, _func_resp = await self.execute_command(command, True)
                if not isinstance(_func_resp, ActionFailure):
                    completed.append(command)
                instant_responses.append(instant_resp)

            return completed, instant_responses
        except Exception as e:
            await printr.print_async(
                f"Error during instant activation in Wingman '{self.wingman_name}': {str(e)}",
                color=LogType.ERROR,
            )
            printr.print(traceback.format_exc(), color=LogType.ERROR, server_only=True)
            return None

    # ───────────────── Command execution ──────────────────────── #

    async def execute_command(
        self, command: CommandConfig, is_instant=False
    ) -> tuple[str | None, str]:
        if not command:
            return None, "Command not found"

        try:
            skill_results: list[tuple[str, str]] = []
            if len(command.actions or []) == 0:
                await printr.print_async(
                    f"No actions found for command: {command.name}",
                    color=LogType.WARNING,
                )
            else:
                skill_results = await self.execute_action(command)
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
            return instant_response, function_response
        except ActionRejected as error:
            await printr.print_async(str(error), color=LogType.WARNING)
            from services.action_speech import reason_for

            if error.status == "PROPOSED":
                return None, ActionFailure("The player was asked to confirm it.")
            # Never a raw status in the speakers: a model call words it (instant_response stays empty), and on
            # instant activation, where no model answers, the Wingman says it in character.
            spoken = None
            if is_instant and self.on_refused and error.status:
                spoken = await self.on_refused(command.name, error.status)
            return spoken, ActionFailure(f"It did not run: {reason_for(error.status) if error.status else error}.")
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
        nothing to trigger. Shared with the System One path so the two can
        never be offered different lists.
        """
        if not self.config.commands:
            return []
        return [
            command
            for command in self.config.commands
            if (not command.force_instant_activation)
            and _command_has_effective_actions(command)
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
                "description": (
                    "Presses the keys of one of the commands below. Only when the user "
                    "asks for this action now, never for a plan, a destination or "
                    "something already done."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command_name": {
                            "type": "string",
                            "description": parameter_description,
                            "enum": [command.name for command in eligible],
                        },
                    },
                    "required": ["command_name"],
                },
            },
        }

    # ───────────────── Action dispatch ────────────────────────── #

    async def execute_action(self, command: CommandConfig) -> list[tuple[str, str]]:
        if not command or not command.actions:
            return []

        from services.action_origin import player_initiated

        if not player_initiated() and any(
            any(value is not None for value in (a.keyboard, a.mouse, a.write, a.joystick, a.sc_action, a.skill_action))
            for a in command.actions
        ):
            if self.propose and await self.propose(command):
                raise ActionRejected("Waiting for player confirmation.", "PROPOSED")
            raise ActionRejected("This command needs a deliberate player request.", "PLAYER_REQUIRED")
        collected: list[tuple[str, str]] = []

        def contains_numpad_key(hotkey: str) -> bool:
            if not hotkey:
                return False
            tokens = hotkey.lower().split("+")
            return any(token.startswith("num ") for token in tokens)

        for action in command.actions:
            use_inputs = True
            if action.sc_action:
                from services.sc_telemetry.service import ScTelemetryService
                if len(command.actions) > 1 and action.sc_action.action_name in POWER_CUTS:
                    ship = (ScTelemetryService().state() or {}).get("vehicle")
                    if ship is not None and not ship["landed"]:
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
                else:
                    raise ActionRejected(f"Star Citizen refused {action.sc_action.action_name}: {result}", result)
            if not use_inputs:
                pass
            elif action.keyboard and _plays_by_strokes(action.keyboard):
                _play_strokes(action.keyboard)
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
                        time.sleep(hold)
                        keyboard.direct_event(
                            action.keyboard.hotkey_codes[0],
                            2 + (1 if action.keyboard.hotkey_extended else 0),
                        )
                    else:
                        keyboard.press(code)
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
                            time.sleep(action.mouse.hold)
                            mouse.release(button=action.mouse.button)
                        else:
                            mouse.click(button=action.mouse.button)
                except ImportError:
                    mouse_denied = True
                if mouse_denied:
                    await printr.print_async(
                        f"Command '{command.name}' of wingman '{self.wingman_name}' could not use the mouse: mouse actions on Linux need root or uinput access.",
                        color=LogType.ERROR,
                    )
                    return collected

            if action.write:
                keyboard.write(action.write)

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

        return collected
