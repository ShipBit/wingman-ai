import json
import random
import string
import asyncio
import time
from typing import TYPE_CHECKING, Optional
from api.enums import SpeechPriority
from api.interface import SettingsConfig, SkillConfig
from skills.skill_base import Skill, tool

if TYPE_CHECKING:
    from wingmen.wingman_context import WingmanContext


class ActualTimer:
    def __init__(
        self,
        delay: int,
        is_loop: bool,
        loops: int,
        silent: bool,
        function_name: str,
        function_arguments: dict[str, any],
    ) -> None:
        self._delay = delay
        self._is_loop = is_loop
        self._loops = loops
        self._silent = silent
        self._function_name = function_name
        self._function_arguments = function_arguments
        letters_and_digits = string.ascii_letters + string.digits
        self._timer_id = "".join(random.choice(letters_and_digits) for _ in range(7))
        self._last_run = self.update_last_run()
        self._deleted = False

    @property
    def delay(self) -> int:
        return int(self._delay)

    @delay.setter
    def delay(self, value: int) -> None:
        self._delay = value

    @property
    def is_loop(self) -> bool:
        return bool(self._is_loop)

    @is_loop.setter
    def is_loop(self, value: bool) -> None:
        self._is_loop = value

    @property
    def loops(self) -> int:
        return int(self._loops)

    @loops.setter
    def loops(self, value: int) -> None:
        self._loops = value

    @property
    def silent(self) -> bool:
        return bool(self._silent)

    @silent.setter
    def silent(self, value: bool) -> None:
        self._silent = value

    @property
    def function_name(self) -> str:
        return str(self._function_name)

    @function_name.setter
    def function_name(self, value: str) -> None:
        self._function_name = value

    @property
    def function_arguments(self) -> dict[str, any]:
        return dict(self._function_arguments)

    @function_arguments.setter
    def function_arguments(self, value: dict[str, any]) -> None:
        self._function_arguments = value

    @property
    def id(self) -> str:
        return str(self._timer_id)

    @id.setter
    def id(self, value: str) -> None:
        self._timer_id = value

    @property
    def last_run(self) -> int:
        return int(self._last_run)

    @last_run.setter
    def last_run(self, value: int) -> None:
        self._last_run = value

    @property
    def deleted(self) -> bool:
        return bool(self._deleted)

    @deleted.setter
    def deleted(self, value: bool) -> None:
        self._deleted = value

    def update_last_run(self) -> int:
        self.last_run = time.time()
        return self.last_run

    def __str__(self) -> str:
        return f"Timer: {self.function_name} with parameters: {self.function_arguments} in {self.delay} seconds."


class Timer(Skill):

    def __init__(
        self,
        config: SkillConfig,
        settings: SettingsConfig,
        wingman: "WingmanContext",
    ) -> None:
        super().__init__(config=config, settings=settings, wingman=wingman)

        self.timers: dict[str, ActualTimer] = {}
        self.available_tools = []
        self.active = False

    async def prepare(self) -> None:
        await super().prepare()
        self.active = True
        self.wingman.run_in_thread(self.start_timer_worker)

    async def unload(self) -> None:
        await super().unload()
        self.active = False

    async def get_prompt(self) -> str | None:
        prompt = await super().get_prompt()
        prompt = f"{prompt or ''}\n\nActive timers:\n{await self.get_timer_status()}"
        return prompt

    @tool(
        description="Set a timer to execute a function after a delay, in background or a loop. Use for scheduling future actions, recurring tasks, or delayed execution. Supports looping for periodic operations. Use silent for example in quick loops."
    )
    async def set_timer(
        self,
        delay: float,
        function_name: str,
        function_arguments_json: str,
        is_loop: bool = False,
        loop_counts: int = -1,
        silent: bool = False,
    ) -> str:
        """
        Set a timer to execute a function after a delay.

        Args:
            delay: The delay in seconds.
            function_name: The name of the function to execute.
            function_arguments_json: The parameters for the function in json format.
            is_loop: Whether the timer should loop.
            loop_counts: Number of loops (-1 for infinite).
            silent: Whether to suppress output.
        """
        if delay <= 0:
            return "Error: Delay must be greater than 0."

        if "." in function_name:
            function_name = function_name.split(".")[1]

        # check if a tool with this name exists
        is_known = self.wingman.tools.has(function_name)

        # if not a tool, it might be a command
        if not is_known and self.wingman.commands.get(function_name):
            function_arguments_json = json.dumps({"command_name": function_name})
            function_name = "execute_command"
            is_known = True

        if not is_known:
            return f"Error: Function '{function_name}' does not exist."

        # Models often send the arguments as an object instead of a JSON string
        if isinstance(function_arguments_json, dict):
            function_arguments = function_arguments_json
        elif not function_arguments_json:
            function_arguments = {}
        else:
            try:
                function_arguments = json.loads(function_arguments_json)
            except (json.JSONDecodeError, TypeError):
                return "Error: Invalid JSON in function_arguments_json."
        if not isinstance(function_arguments, dict):
            return "Error: function_arguments_json must be a JSON object."

        # set timer
        timer = ActualTimer(
            delay=max(1, int(delay)),
            is_loop=is_loop,
            loops=loop_counts,
            silent=silent,
            function_name=function_name,
            function_arguments=function_arguments,
        )
        timer.authorized = self.wingman.player_initiated()
        self.timers[timer.id] = timer
        return f"Timer set with id {timer.id}.\n\n{await self.get_timer_status()}"

    @tool(description="Get a list of all running timers. Keep IDs to yourself.")
    async def get_timer_status(self) -> list[dict[str, any]]:
        """Get a list of all running timers and their remaining time and id."""
        timers = []
        for timer_id, timer in self.timers.items():
            if timer.deleted:
                continue

            timers.append(
                {
                    "id": timer.id,
                    "delay": timer.delay,
                    "is_loop": timer.is_loop,
                    "remaining_loops": (
                        (timer.loops if timer.loops > 0 else "infinite")
                        if timer.is_loop
                        else "N/A"
                    ),
                    "remaining_time_in_seconds": round(
                        max(0, int(timer.delay - (time.time() - timer.last_run)))
                    ),
                }
            )
        return timers

    @tool(description="Cancel a running timer by its id.")
    async def cancel_timer(self, id: str) -> str:
        """
        Cancel a running timer by its id.

        Args:
            id: The id of the timer to cancel.
        """
        if not id or id not in self.timers:
            return f"Timer with id '{str(id)}' not found."

        # we cant delete it here, because we are iterating over the timers in a separate thread
        # so we just mark it for deletion
        self.timers[id].deleted = True
        return f"Timer with id {id} cancelled.\n\n{await self.get_timer_status()}"

    @tool(description="Change a timer's settings.")
    async def change_timer_settings(
        self,
        id: str,
        delay: Optional[float] = None,
        is_loop: Optional[bool] = None,
        loops: Optional[int] = None,
        silent: Optional[bool] = None,
    ) -> str:
        """
        Change a timer's loop and delay settings.

        Args:
            id: The id of the timer to change.
            delay: The new delay in seconds.
            is_loop: Whether the timer should loop.
            loops: Number of remaining loops (-1 for infinite).
            silent: Whether the timer should be silent.
        """
        if not id or id not in self.timers:
            return f"Timer with id '{str(id)}' not found."

        timer = self.timers[id]
        # Changed by someone else, it no longer carries the player's order for a Star Citizen action.
        timer.authorized = timer.authorized and self.wingman.player_initiated()
        if delay is not None:
            timer.delay = max(1, int(delay))
        if is_loop is not None:
            timer.is_loop = bool(is_loop)
        if loops is not None:
            timer.loops = int(loops)
        if silent is not None:
            timer.silent = bool(silent)
        return f"Timer with id '{id}' settings have been changed.\n\n{await self.get_timer_status()}"

    @tool(
        description="Remind the user with a message. Use as 'function_name' in 'set_timer'-tool when user says 'remind me to...', 'don't let me forget...', or needs to be notified about something later."
    )
    async def remind_me(self, message: str) -> str:
        """
        Remind the user with the given message.

        Args:
            message: The message to remind the user with.
        """
        if not message:
            return "This is your reminder, no message was given."
        return message

    async def start_timer_worker(self) -> None:
        while self.active:
            await asyncio.sleep(2)
            if not self.active:
                # Unloaded during the sleep: a timer due now must not fire
                # for a wingman that is gone.
                break
            timers_to_delete = []
            for timer_id, timer in list(self.timers.items()):
                try:
                    if (timer.is_loop and timer.loops == 0) or timer.deleted:
                        timer.deleted = True
                        timers_to_delete.append(timer_id)
                        continue

                    if time.time() - timer.last_run >= timer.delay:
                        await self.execute_timer(timer_id)
                except Exception as e:
                    self.log.error(f"Timer {timer_id} failed: {e}", server_only=True)
                    # Do not retry a failing timer every 2 seconds
                    if timer.is_loop:
                        timer.update_last_run()
                    else:
                        timer.deleted = True

            # delete timers marked for deletion
            for timer_id in timers_to_delete:
                self.timers.pop(timer_id, None)

        # clear timers after unload
        self.timers = {}

    async def execute_timer(self, timer_id: str) -> None:
        if timer_id not in self.timers:
            return

        timer = self.timers[timer_id]
        with self.wingman.player_action(timer.authorized):
            result = await self.wingman.tools.invoke(
                timer.function_name, timer.function_arguments
            )

        response = result.instant_response or result.response
        if response:
            summary = await self._summarize_timer_execution(timer, response)
            if not summary and not timer.silent:
                # Summary failed, speak the plain message instead of staying silent
                summary = str(response)
            if summary:
                await self.wingman.conversation.add_assistant(summary)
                self.log.info(summary)
                await self.wingman.tts.speak(summary, priority=SpeechPriority.EVENT)

        if not timer.is_loop or timer.loops == 1:
            # we cant delete it here, because we are iterating over the timers in a separate thread
            timer.deleted = True
            return

        timer.update_last_run()
        if timer.loops > 0:
            timer.loops -= 1

    async def _summarize_timer_execution(
        self, timer: ActualTimer, response: str
    ) -> str | None:
        if timer.silent:
            return None
        history = self.wingman.conversation.history()
        # Only plain text content of the last few messages (no image parts)
        conversation = "\n".join(
            f"{message.get('role', '')}: {message.get('content')}"
            for message in history[-6:]
            if isinstance(message.get("content"), str)
        )
        prompt = f"""
                    Timed "{timer.function_name}" with "{timer.function_arguments}" was executed.
                    Create a small summary of what was executed.
                    Dont mention it was a function call, go by the meaning.
                    For example dont say command 'LandingGearUp' was executed, say 'Landing gear retracted'.
                    Write the summary in {self.wingman.language.name}.
                    The function response:
                    ```
                    {response}
                    ```
                """
        try:
            summary = await self.wingman.ai.generate(
                prompt,
                data=conversation,
                auto_shorten=True,
            )
            return summary
        except Exception:
            return None
