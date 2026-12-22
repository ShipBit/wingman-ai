"""3.3.2 brings the Stream Deck MCP server to users who already have an mcp.yaml, and the Computer's commands that ask
before they run."""

from unittest.mock import MagicMock

from api.interface import McpConfig
from services.migrations.migration_331_to_332 import STREAM_DECK_SERVER, Migration331To332
from tests.support import template

OTHER = {"name": "x", "display_name": "X", "type": "http", "url": "https://x"}


def migrate(servers):
    return Migration331To332(MagicMock()).migrate_mcp({"servers": servers}, {})["servers"]


def test_the_server_is_added_after_the_users_own_and_off():
    servers = migrate([OTHER])

    assert servers == [OTHER, STREAM_DECK_SERVER]
    assert not McpConfig(servers=servers).servers[1].discoverable_by_default


def test_only_a_server_of_the_same_name_keeps_it_out():
    """The skill Elgato Stream Deck Pages finds the server by its name."""
    by_hand = {**OTHER, "url": "http://localhost:29001/mcp"}
    same_name = {**by_hand, "name": "stream_deck"}

    assert migrate([by_hand]) == [by_hand, STREAM_DECK_SERVER]
    assert migrate([same_name]) == [same_name]


def test_new_and_existing_users_get_the_same_server():
    shipped = {server["name"]: server for server in template("mcp.template.yaml")["servers"]}

    assert shipped["stream_deck"] == STREAM_DECK_SERVER


def test_the_computer_gets_the_commands_that_ask_unless_the_user_has_their_own(monkeypatch):
    migration = Migration331To332(MagicMock())
    shipped = template("Star Citizen/Computer.template.yaml")
    monkeypatch.setattr(migration, "shipped_template", lambda: shipped)
    own = {"name": "Eject me", "actions": [{"keyboard": {"hotkey": "right alt+y"}}]}

    names = [c["name"] for c in migration.migrate_wingman({"name": "Computer", "commands": [own]})["commands"]]

    assert names == ["Eject me", "Emergency Exit", "Self Destruct"]
