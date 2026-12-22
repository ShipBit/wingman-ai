"""An MCP server that another program on this computer serves, such as the Stream Deck app.

The program may start after Wingman or not at all. That is no error to show at every start: Wingman connects once the
program runs, and notices when the program offers other tools than before.
"""

import asyncio
import socket
from types import SimpleNamespace

import pytest

import services.mcp_client as client_module
import services.mcp_registry as registry_module
import services.wingman_mcp_manager as manager_module
from api.enums import McpTransportType
from api.interface import McpConfig, McpServerConfig
from services.mcp_client import McpClient, is_listening, is_local_server
from services.wingman_mcp_manager import WingmanMcpManager


def server(url="http://127.0.0.1:29001/mcp", **kwargs) -> McpServerConfig:
    values = dict(name="deck", display_name="Deck", type=McpTransportType.HTTP, url=url)
    return McpServerConfig(**{**values, **kwargs})


class Program:
    """The other program: whether it runs, and the tools it offers."""

    def __init__(self, monkeypatch):
        self.running = False
        self.failures = 0  # connects that go wrong although the port is open
        self.tools = ["press"]

        async def listening(config):
            return self.running

        for module in (client_module, registry_module, manager_module):
            monkeypatch.setattr(module, "is_listening", listening)

        async def connect_http(client, connection, headers):
            if self.failures:
                self.failures -= 1
                raise ConnectionError("not ready")
            offered = [SimpleNamespace(name=name, description=name, inputSchema=None) for name in self.tools]
            connection.tools = client._build_tools(connection, SimpleNamespace(tools=offered))
            connection.is_connected = True

        monkeypatch.setattr(McpClient, "_connect_http", connect_http)
        monkeypatch.setattr(manager_module, "_LOCAL_SERVER_CHECK_SECONDS", 0.01)


@pytest.fixture
def program(monkeypatch):
    return Program(monkeypatch)


def manager(*servers) -> WingmanMcpManager:
    async def retrieve(**kwargs):
        return ""

    return WingmanMcpManager(
        wingman_name="Computer",
        mcp_client=McpClient(),
        secret_keeper=SimpleNamespace(retrieve=retrieve),
        get_mcp_config=lambda: McpConfig(servers=list(servers)),
        settings=SimpleNamespace(debug_mode=False),
        config=SimpleNamespace(discoverable_mcps=[s.name for s in servers]),
    )


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(
    "config, local",
    [
        (server(), True),
        (server("http://localhost:8080/mcp"), True),
        (server("http://[::1]:8080/mcp", type=McpTransportType.SSE), True),
        (server("https://example.com/mcp"), False),
        (server("http://192.168.1.5:8080/mcp"), False),
        (server(None, type=McpTransportType.STDIO, command="server"), False),
    ],
)
def test_only_a_server_on_this_computer_is_local(config, local):
    assert is_local_server(config) is local


def test_a_program_listens_until_it_is_closed():
    async def run():
        program = await asyncio.start_server(lambda reader, writer: writer.close(), "127.0.0.1", 0)
        config = server(f"http://127.0.0.1:{program.sockets[0].getsockname()[1]}/mcp")
        before = await is_listening(config)
        program.close()
        await program.wait_closed()
        return before, await is_listening(config)

    assert asyncio.run(run()) == (True, False)


def test_localhost_finds_a_program_that_only_listens_on_ipv4(monkeypatch):
    """Windows needs two seconds to refuse a connection to ::1, as long as the whole check may take."""

    async def run():
        program = await asyncio.start_server(lambda reader, writer: writer.close(), "127.0.0.1", 0)
        port = program.sockets[0].getsockname()[1]
        loop = asyncio.get_running_loop()
        connect = loop.sock_connect

        async def slow_ipv6(sock, address):
            if sock.family == socket.AF_INET6:
                await asyncio.sleep(3)
                raise ConnectionRefusedError
            return await connect(sock, address)

        async def both(*args, **kwargs):
            return [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", port, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
            ]

        monkeypatch.setattr(loop, "sock_connect", slow_ipv6)
        monkeypatch.setattr(loop, "getaddrinfo", both)
        try:
            return await is_listening(server(f"http://localhost:{port}/mcp"))
        finally:
            program.close()

    assert asyncio.run(run())


def test_a_program_started_later_is_connected_without_an_error(program):
    async def run():
        mcps = manager(server())
        assert await mcps.init_mcps() == []
        assert "not running" in mcps.mcp_registry.get_server_error("deck")
        assert mcps.mcp_registry.get_meta_tools() == []

        program.running = True
        await until(mcps.mcp_registry.get_connected_server_names)
        assert mcps.mcp_registry.get_server_error("deck") is None
        assert not mcps.mcp_registry.is_not_running("deck")
        await mcps.unload_mcps()

    asyncio.run(run())


def test_a_program_that_answers_a_little_late_is_tried_again_and_a_broken_one_not_for_ever(program, monkeypatch):
    monkeypatch.setattr(manager_module, "_LOCAL_SERVER_TRIES", 3)

    async def run(failures):
        program.running, program.failures = False, failures
        mcps = manager(server())
        await mcps.init_mcps()
        assert mcps.mcp_registry.is_not_running("deck")
        program.running = True
        await until(lambda: mcps._waiting_task.done())
        connected = mcps.mcp_registry.get_connected_server_names()
        await mcps.unload_mcps()
        return connected, program.failures

    assert asyncio.run(run(2)) == ({"deck"}, 0)
    assert asyncio.run(run(10)) == (set(), 7)


def test_a_program_that_never_answers_is_given_up(program, monkeypatch):
    monkeypatch.setattr(manager_module, "_LOCAL_SERVER_TRIES", 3)
    tries = []

    async def hang(client, connection, headers):
        tries.append(1)
        await asyncio.sleep(60)

    monkeypatch.setattr(McpClient, "_connect_http", hang)

    async def run():
        mcps = manager(server(timeout=1))
        await mcps.init_mcps()
        monkeypatch.setattr(mcps, "_prepare_connection_params", params)
        program.running = True
        await until(lambda: mcps._waiting_task.done())
        assert not mcps.mcp_registry.is_not_running("deck")
        assert mcps.mcp_registry.get_server_error("deck")

    async def params(mcp_config):
        return {}, 0.01, None

    asyncio.run(run())
    assert len(tries) == 3


def test_off_and_on_again_during_a_slow_connect_ends_connected(program, monkeypatch):
    async def run():
        mcps = manager(server())
        await mcps.init_mcps()
        connect, slow = McpClient._connect_http, asyncio.Event()

        async def slow_once(client, connection, headers):
            monkeypatch.setattr(McpClient, "_connect_http", connect)
            slow.set()
            await asyncio.sleep(0.8)
            await connect(client, connection, headers)

        monkeypatch.setattr(McpClient, "_connect_http", slow_once)
        program.running = True
        await slow.wait()
        await mcps.disable_mcp("deck")
        assert (await mcps.enable_mcp("deck"))[0]
        await until(lambda: mcps._waiting_task.done())
        connected = mcps.mcp_registry.get_connected_server_names()
        await mcps.unload_mcps()
        return connected

    assert asyncio.run(run()) == {"deck"}


def test_switching_it_on_before_the_program_runs_is_fine_and_off_again_ends_the_wait(program):
    async def run():
        mcps = manager(server())
        ok, _message = await mcps.enable_mcp("deck")
        assert ok

        await mcps.disable_mcp("deck")
        program.running = True
        await asyncio.sleep(0.1)
        assert mcps.mcp_registry.get_connected_server_names() == set()
        assert mcps.mcp_registry.get_server_error("deck") is None

    asyncio.run(run())


def test_unloading_a_wingman_ends_the_wait(program):
    async def run():
        mcps = manager(server())
        await mcps.init_mcps()
        await mcps.unload_mcps()
        assert len(asyncio.all_tasks()) == 1

    asyncio.run(run())


def test_activating_reads_the_tools_again(program):
    async def run():
        program.running = True
        mcps = manager(server(disabled_tools=["delete"]))
        await mcps.init_mcps()
        registry = mcps.mcp_registry

        program.tools = ["list", "execute", "delete"]
        ok, message = await registry.activate_server("deck")

        assert ok and "mcp_deck_execute" in message
        assert [name for name, _ in registry.get_active_tools()] == ["mcp_deck_list", "mcp_deck_execute"]
        assert registry.is_mcp_tool("mcp_deck_execute")
        assert not registry.is_mcp_tool("mcp_deck_press")

    asyncio.run(run())


def test_a_server_switched_off_while_it_is_activated_stays_off(program, monkeypatch):
    async def run():
        program.running = True
        mcps = manager(server())
        await mcps.init_mcps()
        refresh = McpClient.refresh_tools

        async def switched_off_meanwhile(client, connection):
            await mcps.disable_mcp("deck")
            await refresh(client, connection)

        monkeypatch.setattr(McpClient, "refresh_tools", switched_off_meanwhile)
        ok, _message = await mcps.mcp_registry.activate_server("deck")

        assert not ok
        assert mcps.mcp_registry.get_meta_tools() == [] and mcps.mcp_registry.active_server_count == 0

    asyncio.run(run())


def test_a_program_that_was_closed_is_named_to_the_model(program, monkeypatch):
    async def refused(*args):
        raise ConnectionError("refused")

    monkeypatch.setattr(McpClient, "_call_tool_http", refused)

    async def run():
        program.running = True
        mcps = manager(server())
        await mcps.init_mcps()
        registry = mcps.mcp_registry
        await registry.activate_server("deck")

        program.running = False
        assert "not running" in await registry.call_tool("mcp_deck_press", {})
        ok, message = await registry.activate_server("deck")
        assert not ok and "not running" in message

    asyncio.run(run())
