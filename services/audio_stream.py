"""Sends the audio a wingman speaks to a client that listens on /ws/audio.

A turn, a skill or a radio call plays on the event loop of its own thread,
while the websocket belongs to the server's loop. Writing to it from the
playing thread works until the socket's buffer is full. Then the write waits
for a future of the other loop and raises "attached to a different loop", and
on Windows two threads write to the same transport at once, which ends in a
bare AssertionError. The client heard nothing more until it reconnected.

So the player only hands its audio over, and the server's loop sends it in the
order it came. The player does not wait for the client: a slow network must
not make the speakers stutter.
"""

import asyncio
from typing import Awaitable, Callable

from api.enums import LogType
from services.printr import Printr

printr = Printr()


class AudioStreamSender:
    """Create it on the loop that owns the websocket."""

    def __init__(self, send: Callable[[bytes], Awaitable[None]]):
        self._send = send
        self._loop = asyncio.get_running_loop()
        self._chunks: asyncio.Queue[bytes] = asyncio.Queue()
        self._task = self._loop.create_task(self._run())

    def push(self, data: bytes) -> None:
        """Callable from any thread."""
        if self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._enqueue, data)

    def close(self) -> None:
        self._task.cancel()

    def _enqueue(self, data: bytes) -> None:
        if not self._task.done():
            self._chunks.put_nowait(data)

    async def _run(self) -> None:
        while True:
            data = await self._chunks.get()
            try:
                await self._send(data)
            except Exception as e:
                # The client is gone. Its endpoint notices and cleans up.
                printr.print(
                    f"Error sending audio: {str(e)}",
                    server_only=True,
                    color=LogType.ERROR,
                )
                return
