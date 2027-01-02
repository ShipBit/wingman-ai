"""Migration from version 3.3.5 to 3.3.6.

Star Citizen Events: for the place, the jurisdiction and the CrimeStat the telemetry goes first now, and the game log
fills in. Saving a Wingman writes every setting of its skills, so "log" stands in most files although nobody picked it:
it was the default. It becomes "telemetry" there; "telemetry" was always picked and stays as it is. What is heard stays
the user's: the telemetry's switch takes over what the game log's switch said so far. Whoever reads the telemetry with the
game log switched off heard the telemetry all along, so there its switches stay, and arrivals, which are off by default
now, stay on.

This runs once, on the update: a source picked later is never touched again.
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
