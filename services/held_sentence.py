"""What the model says next to a command, kept back until it is true.

A model may answer an order with a sentence and the command in one go:
"Gear is down." and the key press. The sentence was written before anything
happened, so it is only said once every command of the answer ran. If one did
not, it is never said, and the model is asked again with the reason.
"""

from typing import Callable

from services.command_executor import ActionFailure, KeyFallback


class HeldSentence:
    def __init__(self, text: str, commands: int, say: Callable[[str], None]):
        self.text = text
        self.said = False
        self._say = say
        self._commands = commands
        self._ran = 0
        self._dropped = False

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
        return self._ran == self._commands

    def _speak(self) -> None:
        if not self.said and not self._dropped:
            self.said = True
            self._say(self.text)
