"""WingmanMcpManager — owns all MCP discovery, connection, and lifecycle.

Centralises MCP concerns (registry creation, secret injection, timeout
handling, enable/disable, parallel init) in one focused service.
"""

import asyncio
import traceback
from typing import Any, Callable, Optional

from api.commands import McpStateChangedCommand
from api.enums import (
    LogSource,
    LogType,
    McpAuthType,
    McpTransportType,
    WingmanInitializationErrorType,
)
from api.interface import (
    McpServerConfig,
    SettingsConfig,
    WingmanConfig,
    WingmanInitializationError,
)
from services.mcp_client import McpClient, is_listening
from services.mcp_oauth import get_oauth_service
from services.mcp_registry import McpRegistry
from services.printr import Printr
from services.secret_keeper import SecretKeeper

printr = Printr()

_AUTH_HEADER_KEYS = {"authorization", "api-key", "x-api-key"}
_STDIO_DEFAULT_TIMEOUT = 60.0
_HTTP_DEFAULT_TIMEOUT = 30.0
_LOCAL_SERVER_CHECK_SECONDS = 10.0
_LOCAL_SERVER_TRIES = 6


class WingmanMcpManager:
    """Manages MCP server discovery, connection, enable/disable, and teardown."""

    def __init__(
        self,
        wingman_name: str,
        mcp_client: McpClient,
        secret_keeper: SecretKeeper,
        get_mcp_config: Callable,  # callable returning the central mcp_config (from tower)
        settings: SettingsConfig,
        config: WingmanConfig,
    ):
        self.wingman_name = wingman_name
        self.mcp_client = mcp_client
        self.secret_keeper = secret_keeper
        self._get_mcp_config = get_mcp_config
        self.settings = settings
        self.config = config

        # Manager owns its registry and the broadcast callback
        self.mcp_registry = McpRegistry(
            mcp_client,
            wingman_name=wingman_name,
            on_state_changed=self._broadcast_mcp_state_changed,
        )

        # Local servers that are switched on but whose program is not running.
        self._waiting_for: dict[str, McpServerConfig] = {}
        self._waiting_task: Optional[asyncio.Task] = None
        self._switched_off: set[str] = set()
        """Servers the user switched off since they were last on, maybe while one was connecting."""

    # ─────────────────────────── Private ────────────────────────────────────── #

    async def _prepare_connection_params(
        self, mcp_config, log_secret_found: bool = False
    ) -> tuple[dict, float, Optional[Any]]:
        """Build the headers, the timeout and the auth hook for one server.

        The auth hook is None for everything but OAuth servers, where it is a
        provider that sends a stored token and refreshes it when it has expired,
        but never opens a browser — see `services/mcp_oauth.py`.
        """
        headers: dict = {}
        if mcp_config.headers:
            headers.update(mcp_config.headers)

        auth = None
        if mcp_config.auth == McpAuthType.OAUTH:
            auth = get_oauth_service().build_silent_provider(mcp_config)
        elif mcp_config.auth == McpAuthType.API_KEY:
            secret_key = f"mcp_{mcp_config.name}"
            api_key = await self.secret_keeper.retrieve(
                requester=self.wingman_name,
                key=secret_key,
                prompt_if_missing=False,
            )
            if api_key:
                if log_secret_found:
                    printr.print(
                        f"MCP secret '{secret_key}' found ({len(api_key)} chars)",
                        color=LogType.INFO,
                        source_name=self.wingman_name,
                        server_only=True,
                    )
                if not any(k.lower() in _AUTH_HEADER_KEYS for k in headers.keys()):
                    headers["Authorization"] = f"Bearer {api_key}"

        default_timeout = (
            _STDIO_DEFAULT_TIMEOUT
            if mcp_config.type == McpTransportType.STDIO
            else _HTTP_DEFAULT_TIMEOUT
        )
        timeout = (
            float(mcp_config.timeout) if mcp_config.timeout else default_timeout
        )
        return headers, timeout, auth

    def _wait_for(self, mcp_config: McpServerConfig) -> None:
        """Connect to a local server as soon as its program runs."""
        self._waiting_for[mcp_config.name] = mcp_config
        printr.print(
            f"MCP: {mcp_config.display_name} is not running yet, connecting once it is.",
            color=LogType.MCP,
            source_name=self.wingman_name,
            server_only=True,
        )
        if self._waiting_task is None or self._waiting_task.done():
            self._waiting_task = asyncio.create_task(self._connect_when_running())

    async def _connect_when_running(self) -> None:
        failures: dict[str, int] = {}
        while self._waiting_for:
            await asyncio.sleep(_LOCAL_SERVER_CHECK_SECONDS)
            for name, mcp_config in list(self._waiting_for.items()):
                if not await is_listening(mcp_config) or name not in self._waiting_for:
                    continue
                error = await self._connect_quietly(mcp_config)
                if name in self._switched_off:
                    # While it was connecting.
                    await self.mcp_registry.unregister_server(name)
                    continue
                if self.mcp_registry.is_not_running(name):
                    continue
                failures[name] = failures.get(name, 0) + 1 if error else 0
                if failures[name] == 1:
                    self._broadcast_mcp_state_changed()  # the settings show the error
                # A program can open its port before it can answer, so a failure or two mean nothing yet.
                if not error or failures[name] >= _LOCAL_SERVER_TRIES:
                    self._waiting_for.pop(name, None)

    async def _connect_quietly(self, mcp_config: McpServerConfig) -> Optional[str]:
        """Connect without telling the user about a failure, which the MCP settings show. Returns the error."""
        try:
            headers, timeout, auth = await self._prepare_connection_params(mcp_config)
            connection = await asyncio.wait_for(
                self.mcp_registry.register_server(
                    config=mcp_config, headers=headers or None, auth=auth, quiet=True
                ),
                timeout=timeout,
            )
            return None if connection.is_connected else connection.error or "Connection failed."
        except Exception as e:
            error = str(e) or type(e).__name__
            self.mcp_registry.set_server_error(mcp_config.name, error)
            printr.print(
                f"MCP '{mcp_config.display_name}' could not be connected: {e!r}",
                color=LogType.WARNING,
                source_name=self.wingman_name,
                server_only=True,
            )
            return error

    async def _stop_waiting(self) -> None:
        self._waiting_for.clear()
        task, self._waiting_task = self._waiting_task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _broadcast_mcp_state_changed(self):
        if printr._connection_manager:
            printr.ensure_async(
                printr._connection_manager.broadcast(
                    McpStateChangedCommand(wingman_name=self.wingman_name)
                )
            )

    # ─────────────────────────── Public API ─────────────────────────────────── #

    async def enable_mcp(self, mcp_name: str) -> tuple[bool, str]:
        self._switched_off.discard(mcp_name)
        if not self.mcp_client.is_available:
            return False, "MCP SDK not installed."

        if mcp_name in self.mcp_registry.get_connected_server_names():
            return True, f"MCP server '{mcp_name}' is already connected."

        central_mcp_config = self._get_mcp_config()
        mcp_configs = central_mcp_config.servers if central_mcp_config else []

        mcp_config = None
        for cfg in mcp_configs:
            if cfg.name == mcp_name:
                mcp_config = cfg
                break

        if not mcp_config:
            return False, f"MCP server '{mcp_name}' not found in mcp.yaml."

        try:
            headers, timeout, auth = await self._prepare_connection_params(mcp_config)

            connection = await asyncio.wait_for(
                self.mcp_registry.register_server(
                    config=mcp_config,
                    headers=headers if headers else None,
                    auth=auth,
                ),
                timeout=timeout,
            )

            if connection.is_connected:
                tool_count = len(connection.tools)
                return True, f"MCP server '{mcp_name}' enabled with {tool_count} tools."
            elif connection.not_running:
                self._wait_for(mcp_config)
                return True, connection.error
            else:
                error = connection.error or "Connection failed."
                return False, f"MCP server '{mcp_name}' failed to connect: {error}"

        except asyncio.TimeoutError:
            error_msg = f"Connection timed out ({int(timeout)}s)."
            self.mcp_registry.set_server_error(mcp_name, error_msg)
            return False, f"MCP server '{mcp_name}': {error_msg}"

        except Exception as e:
            error_msg = f"Error enabling MCP '{mcp_name}': {str(e)}"
            await printr.print_async(error_msg, color=LogType.ERROR)
            printr.print(traceback.format_exc(), color=LogType.ERROR, server_only=True)
            return False, error_msg

    async def disable_mcp(self, mcp_name: str) -> tuple[bool, str]:
        self._switched_off.add(mcp_name)
        if self._waiting_for.pop(mcp_name, None):
            await self.mcp_registry.unregister_server(mcp_name)
        if mcp_name not in self.mcp_registry.get_connected_server_names():
            return True, f"MCP server '{mcp_name}' is already disconnected."

        try:
            await self.mcp_registry.unregister_server(mcp_name)
            return True, f"MCP server '{mcp_name}' disabled."

        except Exception as e:
            error_msg = f"Error disabling MCP '{mcp_name}': {str(e)}"
            await printr.print_async(error_msg, color=LogType.ERROR)
            printr.print(traceback.format_exc(), color=LogType.ERROR, server_only=True)
            return False, error_msg

    async def init_mcps(self) -> list[WingmanInitializationError]:
        errors = []

        if not self.mcp_client.is_available:
            printr.print(
                f"[{self.wingman_name}] MCP SDK not installed, skipping MCP initialization.",
                color=LogType.WARNING,
                server_only=True,
            )
            return errors

        await self.unload_mcps()

        central_mcp_config = self._get_mcp_config()
        mcp_configs = central_mcp_config.servers if central_mcp_config else []
        if not mcp_configs:
            return errors

        discoverable_mcps = self.config.discoverable_mcps
        mcps_to_connect = [mcp for mcp in mcp_configs if mcp.name in discoverable_mcps]

        if not mcps_to_connect:
            return errors

        async def connect_mcp(mcp_config):
            local_errors = []
            try:
                headers, timeout, auth = await self._prepare_connection_params(
                    mcp_config, log_secret_found=True
                )

                try:
                    connection = await asyncio.wait_for(
                        self.mcp_registry.register_server(
                            config=mcp_config,
                            headers=headers if headers else None,
                            auth=auth,
                        ),
                        timeout=timeout,
                    )
                except asyncio.TimeoutError:
                    error_msg = f"MCP '{mcp_config.display_name}' connection timed out ({int(timeout)}s)."
                    printr.print(
                        error_msg,
                        color=LogType.WARNING,
                        source_name=self.wingman_name,
                        server_only=True,
                    )
                    local_errors.append(
                        WingmanInitializationError(
                            wingman_name=self.wingman_name,
                            message=error_msg,
                            error_type=WingmanInitializationErrorType.MCP_CONNECTION_FAILED,
                        )
                    )
                    return (False, None, local_errors)

                if connection.is_connected:
                    return (
                        True,
                        f"{mcp_config.display_name} ({len(connection.tools)} tools)",
                        local_errors,
                    )
                elif connection.not_running:
                    self._wait_for(mcp_config)
                    return (False, None, local_errors)
                else:
                    error_msg = f"MCP '{mcp_config.display_name}' failed to connect: {connection.error}"
                    local_errors.append(
                        WingmanInitializationError(
                            wingman_name=self.wingman_name,
                            message=error_msg,
                            error_type=WingmanInitializationErrorType.MCP_CONNECTION_FAILED,
                        )
                    )
                    return (False, None, local_errors)

            except Exception as e:
                error_msg = f"MCP '{mcp_config.name}' initialization error: {str(e)}"
                printr.print(
                    error_msg,
                    color=LogType.ERROR,
                    source_name=self.wingman_name,
                    server_only=True,
                )
                printr.print(
                    traceback.format_exc(), color=LogType.ERROR, server_only=True
                )
                local_errors.append(
                    WingmanInitializationError(
                        wingman_name=self.wingman_name,
                        message=error_msg,
                        error_type=WingmanInitializationErrorType.MCP_CONNECTION_FAILED,
                    )
                )
                return (False, None, local_errors)

        connection_tasks = [connect_mcp(mcp) for mcp in mcps_to_connect]
        results = await asyncio.gather(*connection_tasks)

        connected_count = 0
        connected_names = []
        for success, connection_info, mcp_errors in results:
            if success:
                connected_count += 1
                connected_names.append(connection_info)
            errors.extend(mcp_errors)

        if connected_count > 0:
            await printr.print_async(
                f"Discoverable MCP servers connected ({connected_count}): {', '.join(connected_names)}",
                color=LogType.WINGMAN,
                source=LogSource.WINGMAN,
                source_name=self.wingman_name,
                server_only=not self.settings.debug_mode,
            )

        return errors

    async def unload_mcps(self):
        await self._stop_waiting()
        self._switched_off.clear()
        await self.mcp_registry.clear()
