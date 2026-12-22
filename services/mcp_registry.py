"""
MCP Registry with Enum-Based Tool Discovery

This module manages MCP server connections and their tools.
It uses enum-based progressive disclosure where MCP servers are activated via
a constrained enum parameter (no fuzzy search needed).
"""

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

from api.enums import LogType, McpTransportType
from api.interface import McpServerConfig, McpToolInfo
from services.mcp_client import (
    McpClient,
    McpConnection,
    is_listening,
    is_local_server,
    not_running_message,
)
from services.printr import Printr

if TYPE_CHECKING:
    pass

printr = Printr()

_REFRESH_TIMEOUT = 5.0


@dataclass
class McpServerManifest:
    """Lightweight metadata about an MCP server for enum-based discovery."""

    name: str
    """Internal server name (e.g., 'wingman_websearch')"""

    display_name: str
    """Human-readable name (e.g., 'Wingman Web Search')"""

    description: str
    """What the server provides - shown in enum tool description"""

    tool_names: list[str] = field(default_factory=list)
    """Names of tools this server provides (prefixed)"""

    tool_summaries: list[str] = field(default_factory=list)
    """One-line descriptions of each tool"""

    is_connected: bool = False
    """Whether the server is currently connected"""

    discovery_keywords: str = ""
    """Optional keywords to enhance discovery (English only)"""

    @classmethod
    def from_connection(cls, connection: McpConnection) -> "McpServerManifest":
        """Create a manifest from an MCP connection."""
        # Disabled tools are not part of what the model may discover.
        enabled = [t for t in connection.tools if t.is_enabled]
        tool_names = [t.prefixed_name for t in enabled]
        tool_summaries = [t.description[:100] for t in enabled]

        # Join discovery keywords list into string
        discovery_keywords = ""
        if connection.config.discovery_keywords:
            discovery_keywords = ", ".join(connection.config.discovery_keywords)

        return cls(
            name=connection.config.name,
            display_name=connection.config.display_name,
            description=connection.config.description
            or f"MCP server: {connection.config.display_name}",
            tool_names=tool_names,
            tool_summaries=tool_summaries,
            is_connected=connection.is_connected,
            discovery_keywords=discovery_keywords,
        )

    def get_short_description(self, max_length: int = 80) -> str:
        """Get a shortened description for enum display."""
        if len(self.description) <= max_length:
            return self.description
        return self.description[: max_length - 3] + "..."

    def get_discovery_description(self) -> str:
        """Get enriched description for LLM discovery with optional keywords.

        No length limit - frontend can truncate if needed.
        Combines description + optional keywords for better semantic matching.
        """
        result = self.description

        # Add optional discovery keywords if provided
        if self.discovery_keywords:
            result += f". Keywords: {self.discovery_keywords}"

        return result

    def to_summary(self) -> str:
        """Returns a compact string representation for LLM context."""
        status = "🟢 Connected" if self.is_connected else "⚪ Available"
        tools_str = (
            ", ".join(self.tool_names[:5]) if self.tool_names else "No tools loaded"
        )
        if len(self.tool_names) > 5:
            tools_str += f", and {len(self.tool_names) - 5} more"
        return f"**{self.display_name}** (id: {self.name}) [{status}]\n  {self.description}\n  Tools: {tools_str}"


class McpRegistry:
    """
    Central registry for MCP servers with enum-based discovery.

    Enum-based discovery:
    - The activate_mcp_server tool has an enum of all connected server IDs
    - LLM sees descriptions in tool definition and picks the right one
    - No fuzzy search needed - works reliably in any language
    """

    def __init__(
        self,
        mcp_client: McpClient,
        wingman_name: str = "",
        on_state_changed: Optional[Callable[[], None]] = None,
    ):
        self._client = mcp_client
        self._wingman_name = wingman_name
        self._on_state_changed = on_state_changed
        """Optional callback when MCP connection state changes (connect/disconnect)."""

        self._connections: dict[str, McpConnection] = {}
        """Active MCP connections by server name"""

        self._manifests: dict[str, McpServerManifest] = {}
        """Server manifests for progressive disclosure"""

        self._active_servers: set[str] = set()
        """Currently activated servers (their tools are available to LLM)"""

        self._tool_to_server: dict[str, str] = {}
        """Maps prefixed tool names to server names"""

        self._prefixed_to_original: dict[str, str] = {}
        """Maps prefixed tool names to original tool names"""

        self._not_running: set[str] = set()
        """Local servers that are not connected because their program does not run."""

        self._errors: dict[str, str] = {}
        """Why a server is not connected. A server that never connected has no
        entry in _connections, so its error has to live here."""

    async def _notify_state_changed(self):
        """Notify listeners that MCP state has changed."""
        if self._on_state_changed:
            # Small delay to ensure state has fully propagated before UI refresh
            await asyncio.sleep(0.3)
            self._on_state_changed()

    @property
    def client(self) -> McpClient:
        """Access the underlying MCP client."""
        return self._client

    def get_connected_server_names(self) -> set[str]:
        """Get the names of all currently connected servers."""
        return {name for name, conn in self._connections.items() if conn.is_connected}

    def get_server_tools(self, server_name: str) -> list[McpToolInfo]:
        """Get the list of tools for a connected server."""
        connection = self._connections.get(server_name)
        if connection and connection.is_connected:
            return connection.tools
        return []

    def get_server_error(self, server_name: str) -> Optional[str]:
        """Get the error message for a server if connection failed."""
        connection = self._connections.get(server_name)
        if connection and not connection.is_connected and connection.error:
            return connection.error
        return self._errors.get(server_name)

    def is_not_running(self, server_name: str) -> bool:
        """The server is not connected because its program does not run: no error, it connects once it does."""
        return server_name in self._not_running

    def set_server_error(self, server_name: str, error: str) -> None:
        """Set an error message for a server (e.g., on timeout)."""
        self._errors[server_name] = error
        self._not_running.discard(server_name)
        connection = self._connections.get(server_name)
        if connection:
            connection.error = error
            connection.is_connected = False

    async def register_server(
        self,
        config: McpServerConfig,
        headers: Optional[dict[str, str]] = None,
        auto_activate: bool = False,
        auth: Optional[Any] = None,
        quiet: bool = False,
    ) -> McpConnection:
        """
        Register and connect to an MCP server.

        Args:
            config: Server configuration
            headers: Optional headers (e.g., API keys from SecretKeeper)
            auto_activate: Whether to automatically activate the server
            auth: Optional httpx.Auth for OAuth servers
            quiet: A failure goes to the log only

        Returns:
            The connection object
        """
        connection = await self._client.connect(config, headers, auth, quiet=quiet)
        if connection.not_running:
            self._not_running.add(config.name)
        else:
            self._not_running.discard(config.name)

        if connection.is_connected:
            self._errors.pop(config.name, None)
            self._connections[config.name] = connection
            self._index_tools(connection)

            if auto_activate:
                self._active_servers.add(config.name)

            # Notify UI that MCP state has changed (after registry is updated)
            await self._notify_state_changed()
        else:
            self._errors[config.name] = connection.error or "Connection failed."

        return connection

    def _index_tools(self, connection: McpConnection) -> None:
        """Rebuild the manifest and tool maps for one connection.

        Only enabled tools are mapped, so a disabled tool is both invisible to
        the model and refused if a model asks for it by name anyway.
        """
        name = connection.config.name
        self._manifests[name] = McpServerManifest.from_connection(connection)

        for tool in connection.tools:
            self._tool_to_server.pop(tool.prefixed_name, None)
            self._prefixed_to_original.pop(tool.prefixed_name, None)
        for tool in connection.tools:
            if tool.is_enabled:
                self._tool_to_server[tool.prefixed_name] = name
                self._prefixed_to_original[tool.prefixed_name] = tool.name

    async def _refresh_tools(self, connection: McpConnection) -> None:
        """Read the tools of a local server again.

        They change with what the user switches on in the program: Stream Deck
        only offers its tool to press keys while its MCP Deck is on.
        """
        before = connection.tools
        try:
            await asyncio.wait_for(self._client.refresh_tools(connection), _REFRESH_TIMEOUT)
        except Exception as e:
            printr.print(
                f"Could not refresh the tools of '{connection.config.display_name}': {e}",
                color=LogType.WARNING,
                server_only=True,
            )
            return
        if self._connections.get(connection.config.name) is not connection:
            return  # switched off meanwhile
        for tool in before:
            self._tool_to_server.pop(tool.prefixed_name, None)
            self._prefixed_to_original.pop(tool.prefixed_name, None)
        self._index_tools(connection)
        if self._on_state_changed and [t.name for t in before] != [t.name for t in connection.tools]:
            self._on_state_changed()

    async def set_disabled_tools(
        self, server_name: str, disabled_tools: list[str]
    ) -> bool:
        """Apply a new disabled list to a live connection without reconnecting.

        Flipping one switch in the UI must not tear down every server of every
        wingman, which is what a full `init_mcps` would do. Returns False when
        this registry has no connection for the server.
        """
        connection = self._connections.get(server_name)
        if not connection:
            return False

        disabled = set(disabled_tools)
        connection.config.disabled_tools = list(disabled_tools)
        for tool in connection.tools:
            tool.is_enabled = tool.name not in disabled
        self._index_tools(connection)
        await self._notify_state_changed()
        return True

    async def unregister_server(self, server_name: str, notify: bool = True) -> None:
        """Disconnect and remove an MCP server.

        Args:
            server_name: Name of the server to unregister
            notify: Whether to notify UI of state change (set False during batch operations)
        """
        self._errors.pop(server_name, None)
        self._not_running.discard(server_name)
        connection = self._connections.get(server_name)
        if connection:
            # Remove tool mappings
            for tool in connection.tools:
                self._tool_to_server.pop(tool.prefixed_name, None)
                self._prefixed_to_original.pop(tool.prefixed_name, None)

            await self._client.disconnect(connection)
            self._connections.pop(server_name, None)
            self._manifests.pop(server_name, None)
            self._active_servers.discard(server_name)

            # Notify UI that MCP state has changed (skip during batch operations)
            if notify:
                await self._notify_state_changed()

    async def clear(self) -> None:
        """Disconnect from all servers and clear the registry.

        This batches disconnections and only sends a single UI notification at the end.
        """
        self._errors.clear()
        self._not_running.clear()
        server_names = list(self._connections.keys())
        if not server_names:
            return

        # Disconnect all servers in parallel without individual notifications
        await asyncio.gather(*[self.unregister_server(name, notify=False) for name in server_names])

        # Send a single notification after all disconnections complete
        await self._notify_state_changed()

    def get_connected_servers(self) -> list[McpServerManifest]:
        """Get all connected MCP server manifests."""
        return [m for m in self._manifests.values() if m.is_connected]

    async def activate_server(self, server_name: str) -> tuple[bool, str]:
        """
        Activate an MCP server, making its tools available to the LLM.

        Returns:
            (success, message) tuple
        """
        if server_name not in self._connections:
            available = ", ".join(self._manifests.keys())
            return (
                False,
                f"MCP server '{server_name}' not found. Available: {available}",
            )

        connection = self._connections[server_name]
        if not connection.is_connected:
            return False, f"MCP server '{server_name}' is not connected."

        if is_local_server(connection.config):
            if not await is_listening(connection.config):
                return False, not_running_message(connection.config)
            if connection.config.type == McpTransportType.HTTP:
                await self._refresh_tools(connection)
            if self._connections.get(server_name) is not connection:
                return False, f"MCP server '{server_name}' is not connected."

        self._active_servers.add(server_name)
        manifest = self._manifests[server_name]
        tools_str = ", ".join(manifest.tool_names[:5])
        if len(manifest.tool_names) > 5:
            tools_str += f", +{len(manifest.tool_names) - 5} more"

        await printr.print_async(
            f"MCP activated: {manifest.display_name}",
            color=LogType.MCP,
            source_name=self._wingman_name if self._wingman_name else None,
        )
        return (
            True,
            f"Activated '{manifest.display_name}'. Available tools: {tools_str}",
        )

    def deactivate_server(self, server_name: str) -> tuple[bool, str]:
        """Deactivate an MCP server, removing its tools from availability."""
        if server_name not in self._active_servers:
            return False, f"MCP server '{server_name}' is not active."

        self._active_servers.discard(server_name)
        manifest = self._manifests.get(server_name)
        display_name = manifest.display_name if manifest else server_name

        printr.print(
            f"MCP deactivated: {display_name}",
            color=LogType.MCP,
            source_name=self._wingman_name if self._wingman_name else None,
            server_only=True,  # Deactivation is internal, keep in log
        )
        return True, f"Deactivated '{display_name}'."

    def reset_activations(self) -> None:
        """Reset all server activations (called on conversation reset)."""
        if self._active_servers:
            count = len(self._active_servers)
            printr.print(
                f"Conversation reset: deactivating {count} MCP server(s)",
                color=LogType.MCP,
                source_name=self._wingman_name if self._wingman_name else None,
                server_only=True,  # Reset is internal, keep in log
            )
        self._active_servers.clear()

    def get_connection_for_tool(
        self, prefixed_tool_name: str
    ) -> Optional[McpConnection]:
        """Get the connection that provides a given tool."""
        server_name = self._tool_to_server.get(prefixed_tool_name)
        if server_name:
            return self._connections.get(server_name)
        return None

    def get_original_tool_name(self, prefixed_tool_name: str) -> Optional[str]:
        """Get the original tool name from a prefixed name."""
        return self._prefixed_to_original.get(prefixed_tool_name)

    def get_active_tools(self) -> list[tuple[str, dict]]:
        """
        Get tool definitions from all active MCP servers.

        Returns:
            List of (prefixed_tool_name, tool_definition) tuples
        """
        tools = []
        for server_name in self._active_servers:
            connection = self._connections.get(server_name)
            if connection and connection.is_connected:
                tools.extend(self._client.get_tool_definitions(connection))
        return tools

    def get_all_tools(self) -> list[tuple[str, dict]]:
        """
        Get tool definitions from ALL connected MCP servers (regardless of activation).

        Returns:
            List of (prefixed_tool_name, tool_definition) tuples
        """
        tools = []
        for connection in self._connections.values():
            if connection.is_connected:
                tools.extend(self._client.get_tool_definitions(connection))
        return tools

    def get_meta_tools(self) -> list[tuple[str, dict]]:
        """
        Returns meta-tools for enum-based MCP server discovery.
        Uses enum constraint for reliable activation in any language.
        """
        connected = self.get_connected_servers()

        if not connected:
            return []  # No MCP servers connected

        # Build enum values (server IDs)
        server_ids = [m.name for m in connected]

        # Build descriptions for the tool (helps LLM choose correctly)
        server_descriptions = []
        for m in connected:
            discovery_desc = m.get_discovery_description()
            server_descriptions.append(f"- {m.name}: {discovery_desc}")

        descriptions_block = "\n".join(server_descriptions)

        return [
            (
                "activate_mcp_server",
                {
                    "type": "function",
                    "function": {
                        "name": "activate_mcp_server",
                        "description": f"Activate an MCP server to use its tools. Pick based on what you need:\n\n{descriptions_block}",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "server_name": {
                                    "type": "string",
                                    "enum": server_ids,
                                    "description": "The MCP server to activate",
                                },
                            },
                            "required": ["server_name"],
                        },
                    },
                },
            ),
            (
                "list_active_mcp_servers",
                {
                    "type": "function",
                    "function": {
                        "name": "list_active_mcp_servers",
                        "description": "List currently activated MCP servers and their available tools.",
                        "parameters": {
                            "type": "object",
                            "properties": {},
                        },
                    },
                },
            ),
        ]

    async def execute_meta_tool(
        self, tool_name: str, parameters: dict
    ) -> tuple[str, bool]:
        """
        Execute an MCP meta-tool.

        Returns:
            (result_string, tools_changed) - tools_changed indicates if the LLM
            should receive an updated tool list
        """
        # Debug logging for developers (server-only)
        printr.print(
            f"Meta-tool called: {tool_name}({parameters})",
            color=LogType.MCP,
            source_name=self._wingman_name if self._wingman_name else None,
            server_only=True,
        )

        if tool_name == "activate_mcp_server":
            server_name = parameters.get("server_name", "")
            success, message = await self.activate_server(server_name)
            return message, success

        elif tool_name == "list_active_mcp_servers":
            if not self._active_servers:
                return (
                    "No MCP servers are currently active. Use activate_mcp_server to enable one.",
                    False,
                )

            parts = [
                f"Currently active MCP servers ({len(self._active_servers)} total):\n"
            ]
            for server_name in sorted(self._active_servers):
                manifest = self._manifests.get(server_name)
                if manifest:
                    tools = (
                        ", ".join(manifest.tool_names)
                        if manifest.tool_names
                        else "no tools"
                    )
                    parts.append(f"- {manifest.display_name}: {tools}")
            return "\n".join(parts), False

        return f"Unknown MCP meta-tool: {tool_name}", False

    def is_meta_tool(self, tool_name: str) -> bool:
        """Check if a tool name is an MCP meta-tool."""
        return tool_name in {"activate_mcp_server", "list_active_mcp_servers"}

    def is_mcp_tool(self, tool_name: str) -> bool:
        """Check if a tool name is from an MCP server."""
        return tool_name in self._tool_to_server

    async def call_tool(
        self,
        prefixed_tool_name: str,
        arguments: dict[str, Any],
    ) -> str:
        """
        Call an MCP tool by its prefixed name.

        Args:
            prefixed_tool_name: The prefixed tool name (e.g., 'mcp_context7_resolve_library')
            arguments: Tool arguments

        Returns:
            The tool result as a string
        """
        connection = self.get_connection_for_tool(prefixed_tool_name)
        if not connection:
            return f"Error: No MCP server found for tool {prefixed_tool_name}"

        original_name = self.get_original_tool_name(prefixed_tool_name)
        if not original_name:
            return f"Error: Could not resolve tool name {prefixed_tool_name}"

        return await self._client.call_tool(connection, original_name, arguments)

    @property
    def server_count(self) -> int:
        """Number of connected servers."""
        return len(self._connections)

    @property
    def active_server_count(self) -> int:
        """Number of currently active servers."""
        return len(self._active_servers)

    @property
    def active_server_names(self) -> set[str]:
        """Names of currently active servers."""
        return self._active_servers.copy()
