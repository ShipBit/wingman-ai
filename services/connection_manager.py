from __future__ import annotations

import asyncio
from enum import Enum
from typing import Any

from fastapi import WebSocket

from api.commands import WebSocketCommandModel
from api.enums import LogType


class ConnectionManager:
    """Singleton"""

    _instance = None

    def __new__(cls) -> "ConnectionManager":
        if cls._instance is None:
            cls._instance = super(ConnectionManager, cls).__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        if not hasattr(self, "active_connections"):
            self.active_connections: list[WebSocket] = []
            self.message_queue: list[WebSocketCommandModel] = []
            self._lock: asyncio.Lock = asyncio.Lock()
            self._send_locks: dict[int, asyncio.Lock] = {}
            self._main_loop: asyncio.AbstractEventLoop | None = None

    def set_main_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._main_loop = loop

    async def _on_main_loop(self, coro) -> None:
        """Run `coro` on the main loop. From another loop it is handed over
        and the caller goes on at once, like Printr.print: a turn never waits
        for the client, and a busy main loop cannot hold up a turn. The main
        loop runs what it is handed in order.

        The WebSockets and the locks here belong to the main loop, but each
        turn and many skills run on loops of their own. A lock the main loop
        holds raises RuntimeError when another loop waits for it; the send
        then counted as failed and the socket was closed from the turn's
        thread. On Windows that cancels the socket's pending read under the
        main loop, which ended it ("invalid state")."""
        loop = self._main_loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is None or running is loop or loop.is_closed() or not loop.is_running():
            await coro
        else:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            future.add_done_callback(self._log_failure)

    @staticmethod
    def _log_failure(future) -> None:
        """Nobody awaits a handed-over message, so its error is logged here."""
        if future.cancelled() or future.exception() is None:
            return
        from services.printr import Printr

        Printr().print(
            f"A client message failed on the main loop: {future.exception()!r}",
            color=LogType.ERROR,
            server_only=True,
        )

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self.active_connections.append(websocket)
            self._send_locks[id(websocket)] = asyncio.Lock()

    async def client_ready(self, websocket: WebSocket) -> None:
        await self._broadcast_queued_messages(websocket)

    def _enum_encoder(self, obj: Any) -> Any:
        if isinstance(obj, Enum):
            return obj.value
        raise TypeError(
            f"Object of type {obj.__class__.__name__} is not JSON serializable"
        )

    async def _send_text(self, websocket: WebSocket, json_str: str) -> bool:
        """Send one message to one client. Returns False if the client is gone.

        Sends to the same socket are serialized: large payloads (e.g. a generated
        image as a data URL) fill the transport buffer, and a second send landing
        in the middle of that raises BufferError deep inside asyncio. Every
        failure is swallowed here - a broken WebSocket must never abort the caller,
        which used to kill the running tool call and swallow the Wingman's answer."""
        lock = self._send_locks.get(id(websocket))
        try:
            if lock is None:
                await websocket.send_text(json_str)
            else:
                async with lock:
                    await websocket.send_text(json_str)
            return True
        except Exception:
            return False

    async def _close(self, websocket: WebSocket) -> None:
        """Close a socket, ignoring anything it throws on the way out."""
        try:
            await websocket.close()
        except Exception:
            pass

    async def _broadcast_queued_messages(self, websocket: WebSocket) -> None:
        while True:
            async with self._lock:
                if not self.message_queue:
                    return
                payload = self.message_queue.pop(0)

            if not await self._send_text(websocket, payload.model_dump_json()):
                # Client is gone (sleep/tab discard/server restart). Stop flushing.
                await self.disconnect(websocket)
                return

    # State updates, not events: a client that connects later reads the
    # current state itself. Queued, an old one would arrive after the state
    # had changed - a log reader stopped in the meantime still warned that it
    # cannot find the game.
    EPHEMERAL = (
        "core_state_changed",
        "sc_gamelog_state_changed",
        "sc_telemetry_state_changed",
        "poe2_status_changed",
        "poe2_rate_wait",
        "poe2_live_state",
        "poe2_vendor",
        "poe2_vendor_close",
        "poe2_tree_changed",
        "poe2_characters_changed",
        # Moments: an overlay that pops up later for an old copy only confuses.
        "poe2_item_copied",
        "poe2_search_results",
        "poe2_toggle_overlay",
        "poe2_show_tree",
        "poe2_character_switched",
    )

    async def broadcast(self, command: WebSocketCommandModel) -> None:
        await self._on_main_loop(self._broadcast(command))

    async def _broadcast(self, command: WebSocketCommandModel) -> None:
        json_str = command.model_dump_json()

        async with self._lock:
            connections_snapshot = list(self.active_connections)

        if not connections_snapshot:
            if command.command not in self.EPHEMERAL:
                async with self._lock:
                    self.message_queue.append(command)
            return

        stale_connections: list[WebSocket] = []
        for connection in connections_snapshot:
            if not await self._send_text(connection, json_str):
                stale_connections.append(connection)

        if stale_connections:
            async with self._lock:
                for ws in stale_connections:
                    if ws in self.active_connections:
                        self.active_connections.remove(ws)
                    self._send_locks.pop(id(ws), None)

            for ws in stale_connections:
                await self._close(ws)

            async with self._lock:
                has_live_connections = bool(self.active_connections)

            if not has_live_connections and command.command not in self.EPHEMERAL:
                async with self._lock:
                    self.message_queue.append(command)

    async def send_to(
        self, command: WebSocketCommandModel, websocket: WebSocket
    ) -> None:
        """Send a command to a specific client."""
        await self._on_main_loop(self._send_to(command, websocket))

    async def _send_to(
        self, command: WebSocketCommandModel, websocket: WebSocket
    ) -> None:
        if not await self._send_text(websocket, command.model_dump_json()):
            await self.disconnect(websocket)

    async def disconnect(self, websocket: WebSocket) -> None:
        await self._on_main_loop(self._disconnect(websocket))

    async def _disconnect(self, websocket: WebSocket) -> None:
        async with self._lock:
            if websocket in self.active_connections:
                self.active_connections.remove(websocket)
            self._send_locks.pop(id(websocket), None)

        await self._close(websocket)

    async def shutdown(self) -> None:
        await self._on_main_loop(self._shutdown())

    async def _shutdown(self) -> None:
        async with self._lock:
            websockets = list(self.active_connections)
            self.active_connections.clear()
            self._send_locks.clear()

        for websocket in websockets:
            await self._close(websocket)
