"""Migration from version 3.3.5 to 3.3.6.

Star Citizen Events: for the place, the jurisdiction and the CrimeStat the telemetry goes first now, and the game log
fills in. Saving a Wingman writes every setting of its skills, so "log" stands in most files although nobody picked it:
it was the default. It becomes "telemetry" there; "telemetry" was always picked and stays as it is. What is heard stays
the user's: the telemetry's switch takes over what the game log's switch said so far. Whoever reads the telemetry with the
game log switched off heard the telemetry all along, so there its switches stay, and arrivals, which are off by default
now, stay on.

This runs once, on the update: a source picked later is never touched again.

The StarHead MCP server says what it knows: ship components, mining and salvage gear, FPS equipment, crafting and
places. Its description and keywords are all the AI sees before it activates a server, and they named only ships, trade
routes and prices, so questions about a mining laser never got there. `mcp.yaml` belongs to the user once it exists, so
the new text has to be brought in here. The description and the keywords are each replaced only where they are still
the shipped ones.
"""

from services.migrations.base_migration import BaseMigration

EVENTS_SKILL = "sc_game_events"
EVENTS_MODULE = "skills.sc_game_events.main"
EVENTS_NAME = "ScGameEvents"

# source: (the telemetry's switch, the game log's switches that all had to be on, with their defaults in 3.3.5)
SOURCES = {
    "source_location": ("react_tm_location", {"react_location": False, "react_location_updates": True}),
    "source_jurisdiction": ("react_tm_jurisdiction", {"react_safety": True, "react_jurisdiction_change": True}),
    "source_crime_stat": ("react_tm_crime_stat", {"react_safety": True, "react_crimestat_increased": True}),
}

STARHEAD = "wingman_starhead"

# As in templates/configs/mcp.template.yaml in 3.3.5 and when 3.3.6 shipped. Copied, not read from there: a migration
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


class Migration335To336(BaseMigration):
    """Migration from 3.3.5 to 3.3.6."""

    old_version = "3_3_5"
    new_version = "3_3_6"

    only_telemetry = False
    """Set by migrate_settings, which runs before the Wingmen: the telemetry is on and the game log is off."""

    def migrate_settings(self, old: dict) -> dict:
        log, telemetry = old.get("sc_gamelog") or {}, old.get("sc_telemetry") or {}
        self.only_telemetry = log.get("enabled") is False and telemetry.get("enabled") is True
        return old

    def migrate_wingman(self, old: dict) -> dict:
        skills = [s for s in old.get("skills") or [] if isinstance(s, dict) and EVENTS_SKILL in str(s.get("module"))]
        if self.only_telemetry and not skills and EVENTS_NAME in (old.get("discoverable_skills") or []):
            skills = [{"module": EVENTS_MODULE}]
            old["skills"] = (old.get("skills") or []) + skills
        for skill in skills:
            stored = skill.get("custom_properties")
            if not isinstance(stored, list) or not stored:
                if not self.only_telemetry:
                    continue  # Nothing saved: the new defaults apply.
                stored = skill["custom_properties"] = []
            values = {p["id"]: p for p in stored if isinstance(p, dict) and "id" in p}

            def put(key: str, value) -> None:
                if key in values:
                    values[key]["value"] = value
                else:
                    values[key] = {"id": key, "value": value}
                    stored.append(values[key])

            for source, (switch, log_switches) in SOURCES.items():
                if values.get(source, {}).get("value") == "telemetry":
                    continue
                put(source, "telemetry")
                if self.only_telemetry:
                    put(switch, values.get(switch, {}).get("value") is not False)
                else:
                    put(switch, all(values.get(key, {}).get("value", default) is not False for key, default in log_switches.items()))
                self.log(f"- Star Citizen Events: {source} is the telemetry now, the game log fills in")
        return old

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
