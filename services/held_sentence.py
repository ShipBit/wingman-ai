"""What the model says along with a command, kept back until it is true.

The confirmation comes in the call itself, in its ``say`` field, so that a
command needs no second model call for a "done". Some models write a sentence
next to the call instead.

Either way it was written before anything happened, so it is only said once
every command of the answer ran. If one did not, it is never said, and the
model is asked again with the reason.
"""

import json
from typing import Callable

from services.command_executor import ActionFailure, KeyFallback



def arguments_of(tool_call) -> dict:
    """The arguments of a call, empty when they are broken."""
    arguments = tool_call.function.arguments
    if not isinstance(arguments, dict):  # Mistral returns a dict
        try:
            arguments = json.loads(arguments or "{}")
        except (TypeError, ValueError):
            return {}
    return arguments if isinstance(arguments, dict) else {}


def confirmation_of(tool_calls) -> str:
    """What the commands of one answer say, each sentence once. Empty when the model left the field out."""
    said = [str(arguments_of(call).get("say") or "").strip() for call in tool_calls]
    return " ".join(dict.fromkeys(sentence for sentence in said if sentence))


class HeldSentence:
    def __init__(self, text: str, commands: int, say: Callable[[str], None]):
        self.text = text
        self.said = False
        self._say = say
        self._commands = commands
        self._ran = 0
        self._dropped = False
        self.untold = 0
        """Commands that report something the model could not know when it
        wrote the sentence. While there are any, it is asked again."""

    def nothing_left_to_fail(self) -> None:
        """The running command only has a key to hold or a pause to wait for.
        Good enough to speak if it is the last one and the others ran: Core
        knows nothing more at the end of it than it does now."""
        if self._ran == self._commands - 1:
            self._speak()

    def finished(self, result: str) -> None:
        """A command came back. A key that was pressed because the game could
        not be asked may have toggled the wrong way: a sentence that names a
        state would be a guess."""
        if not isinstance(result, (ActionFailure, KeyFallback)):
            self._ran += 1
        if self.all_ran:
            self._speak()

    def drop(self) -> None:
        """Something else is said in its place."""
        self._dropped = True

    @property
    def all_ran(self) -> bool:
        """Every command did what the sentence says, so the turn can end."""
        return self._ran == self._commands and not self.untold

    def _speak(self) -> None:
        if not self.said and not self._dropped and not self.untold:
            self.said = True
            self._say(self.text)
