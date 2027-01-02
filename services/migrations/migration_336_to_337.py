"""Migration from version 3.3.6 to 3.3.7.

The StarHead MCP server says what it knows: ship components, mining and salvage gear, FPS equipment, crafting and
places. Its description and keywords are all the AI sees before it activates a server, and they named only ships, trade
routes and prices, so questions about a mining laser never got there. `mcp.yaml` belongs to the user once it exists, so
the new text has to be brought in here. The description and the keywords are each replaced only where they are still
the shipped ones.
"""

from services.migrations.base_migration import BaseMigration

STARHEAD = "wingman_starhead"

# As in templates/configs/mcp.template.yaml in 3.3.5 and when 3.3.7 shipped. Copied, not read from there: a migration
# gives the same result whatever the template says later.
OLD_DESCRIPTION = (
    "Star Citizen game data. Ship info, trading routes, commodity prices. StarHead API for live SC data."
)
OLD_KEYWORDS = [
    "Star Citizen",
    "SC",
    "trading",
    "ships",
    "commodities",
    "routes",
    "cargo",
    "profit",
    "market prices",
]
NEW_DESCRIPTION = (
    "Star Citizen game data from StarHead: ships and their loadouts, ship components (weapons, shields, power plants, "
    "coolers, quantum drives), mining lasers and modules, salvage gear, FPS weapons, armor and tools. Stats, what fits "
    "a ship, where to buy it and for how much. Also trade routes, commodity prices, mining locations, crafting "
    "blueprints and places."
)
NEW_KEYWORDS = OLD_KEYWORDS + [
    "components",
    "loadout",
    "weapons",
    "shield",
    "power plant",
    "cooler",
    "quantum drive",
    "mining laser",
    "mining",
    "salvage",
    "scraper",
    "armor",
    "FPS gear",
    "where to buy",
    "crafting",
    "blueprint",
]


class Migration336To337(BaseMigration):
    """Migration from 3.3.6 to 3.3.7."""

    old_version = "3_3_6"
    new_version = "3_3_7"

    def migrate_mcp(self, old: dict, new: dict) -> dict:
        if not old:
            # No mcp.yaml before this point, so the template is already right.
            return new
        servers = old.get("servers")
        if not isinstance(servers, list):
            self.log_warning("mcp.yaml has no server list, leaving it alone.")
            return old
        for server in servers:
            if not isinstance(server, dict) or server.get("name") != STARHEAD:
                continue
            if server.get("description") == OLD_DESCRIPTION:
                server["description"] = NEW_DESCRIPTION
                self.log("- StarHead's description names components, mining, salvage and FPS gear")
            if server.get("discovery_keywords") == OLD_KEYWORDS:
                server["discovery_keywords"] = list(NEW_KEYWORDS)
                self.log("- StarHead got keywords for components, mining, salvage and FPS gear")
        return old
