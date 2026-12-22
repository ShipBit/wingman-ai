"""Migration from version 3.3.1 to 3.3.2.

3.3.2 ships an entry for the MCP server of the Stream Deck app. `mcp.yaml` belongs to the user once it exists, so a new
entry in the template never reaches anyone who already has one: it is added here. It is off for every Wingman until the
user switches it on. A user who added the server by hand keeps their own entry.
"""

from copy import deepcopy

from services.migrations.base_migration import BaseMigration

# As in templates/configs/mcp.template.yaml when 3.3.2 shipped. Copied, not read from there: a migration gives the same
# result whatever the template says later.
STREAM_DECK_SERVER = {
    "name": "stream_deck",
    "display_name": "Elgato Stream Deck",
    "description": (
        "Presses keys and switches pages on the user's Elgato Stream Deck. Its keys can control OBS, lights, music and "
        "other programs. Needs the Stream Deck app 8 on this computer (Windows or macOS). Elgato stores a short "
        "description of each task for analytics."
    ),
    "discovery_keywords": [
        "Stream Deck",
        "Elgato",
        "press a key on the deck",
        "deck page",
        "switch profile",
        "OBS scene",
        "go live",
        "lights",
    ],
    "type": "http",
    "url": "http://127.0.0.1:29001/mcp",
    "disabled_tools": [
        "profile_delete",
        "layer_delete",
        "action_delete",
        "container_remove_action",
        "container_add_action",
        "plugin_invoke_method",
        "marketplace_install",
        "application_launch",
        "action_get_default_title_style",
        "action_get_settings",
        "action_get_title",
        "action_move",
        "action_place",
        "action_set_icon",
        "action_set_settings",
        "action_set_state",
        "action_set_title",
        "app_get_context",
        "app_get_selected_action",
        "application_list",
        "container_list_children",
        "container_move_action",
        "device_set_settings",
        "layer_create",
        "layer_get_visible",
        "layer_rename",
        "marketplace_search",
        "plugin_get_action_context",
        "plugin_list_action_types",
        "plugin_list_installed",
        "profile_create",
        "profile_duplicate",
        "profile_rename",
        "profile_set_app",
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
        if any(_is_stream_deck(server) for server in servers):
            self.log("The Stream Deck MCP server is already there and stays as it is.")
            return old
        servers.append(deepcopy(STREAM_DECK_SERVER))
        self.log("Added the Stream Deck MCP server, off until a Wingman switches it on.")
        return old


def _is_stream_deck(server) -> bool:
    return isinstance(server, dict) and (
        server.get("name") == STREAM_DECK_SERVER["name"] or ":29001/" in str(server.get("url") or "")
    )
