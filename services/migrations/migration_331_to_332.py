"""Migration from version 3.3.1 to 3.3.2.

3.3.2 ships an entry for the MCP server of the Stream Deck app. `mcp.yaml` belongs to the user once it exists, so a new
entry in the template never reaches anyone who already has one: it is added here. It is off for every Wingman until the
user switches it on. An entry the user made for the same server under another name stays next to it: the skill Elgato
Stream Deck Pages finds the server by this name.
"""

from copy import deepcopy

from services.migrations.base_migration import BaseMigration

# As in templates/configs/mcp.template.yaml when 3.3.2 shipped. Copied, not read from there: a migration gives the same
# result whatever the template says later.
STREAM_DECK_SERVER = {
    "name": "stream_deck",
    "display_name": "Elgato Stream Deck",
    "description": (
        "Runs and sets up the user's Elgato Stream Deck: press keys, switch pages and profiles, add, change and move "
        "keys, build pages, brightness. Its keys can control OBS, lights, music and other programs. Needs the Stream "
        "Deck app 8 on this computer (Windows or macOS). Elgato stores a short description of each task for analytics."
    ),
    "hint": {
        "en": (
            "Switch on the HTTP server in the Stream Deck app (Preferences > AI). To let your Wingman press keys, switch "
            "on the MCP Deck there too and put those keys on it."
        ),
        "de": (
            "Schalte in der Stream-Deck-App den HTTP-Server ein (Einstellungen > AI). Soll dein Wingman Tasten drücken, "
            "schalte dort auch das MCP Deck ein und leg diese Tasten darauf."
        ),
    },
    "discovery_keywords": [
        "Stream Deck",
        "Elgato",
        "press a key on the deck",
        "deck page",
        "deck key",
        "deck brightness",
        "switch profile",
        "OBS scene",
        "go live",
        "lights",
    ],
    "type": "http",
    "url": "http://127.0.0.1:29001/mcp",
    "auth": "none",
    "disabled_tools": [
        "profile_delete",
        "marketplace_search",
        "marketplace_install",
        "application_launch",
    ],
    "discoverable_by_default": False,
}


class Migration331To332(BaseMigration):
    """Migration from 3.3.1 to 3.3.2."""

    old_version = "3_3_1"
    new_version = "3_3_2"

    def migrate_mcp(self, old: dict, new: dict) -> dict:
        if not old:
            return new
        servers = old.get("servers")
        if not isinstance(servers, list):
            self.log_warning("mcp.yaml has no server list, so the Stream Deck entry is not added.")
            return old
        if any(isinstance(s, dict) and s.get("name") == STREAM_DECK_SERVER["name"] for s in servers):
            self.log("There already is an MCP server 'stream_deck', which stays as it is.")
            return old
        servers.append(deepcopy(STREAM_DECK_SERVER))
        self.log("Added the Stream Deck MCP server, off until a Wingman switches it on.")
        return old
