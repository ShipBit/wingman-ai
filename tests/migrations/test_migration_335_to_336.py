"""3.3.6: the telemetry goes first in Star Citizen Events, also for Wingmen saved before, and nobody hears more or less.
The text the AI picks StarHead by covers all StarHead knows, also for users who already have an mcp.yaml."""

from copy import deepcopy
from unittest.mock import MagicMock

from services.migrations.migration_335_to_336 import OLD_DESCRIPTION, OLD_KEYWORDS, Migration335To336
from tests.support import template


def migrate(**saved):
    wingman = {"skills": [
        {"module": "skills.other.main", "custom_properties": [{"id": "source_location", "value": "log"}]},
        {"module": "skills.sc_game_events.main", "custom_properties": [{"id": k, "value": v} for k, v in saved.items()]}]}
    other, events = Migration335To336(MagicMock()).migrate_wingman(wingman)["skills"]
    assert other["custom_properties"] == [{"id": "source_location", "value": "log"}]
    return {p["id"]: p["value"] for p in events["custom_properties"]}


def test_the_old_default_becomes_the_telemetry_and_the_switches_keep_what_was_heard():
    values = migrate(source_location="log", source_jurisdiction="log", source_crime_stat="log", source_money="log",
                     react_location=False, react_tm_location=True, react_jurisdiction_change=False, react_tm_jurisdiction=True)

    assert {values[k] for k in ("source_location", "source_jurisdiction", "source_crime_stat")} == {"telemetry"}
    assert values["source_money"] == "log"
    assert values["react_tm_location"] is False and values["react_tm_jurisdiction"] is False
    assert values["react_tm_crime_stat"] is True


def test_arrivals_someone_switched_on_stay_on_also_without_a_saved_source():
    values = migrate(react_location=True)

    assert values["source_location"] == "telemetry" and values["react_tm_location"] is True


def test_the_telemetry_someone_picked_stays_as_it_is():
    saved = {"source_location": "telemetry", "react_tm_location": True, "react_location": False}

    assert migrate(**saved).items() >= saved.items()


def test_a_wingman_without_saved_settings_is_left_alone():
    assert migrate() == {}
    assert Migration335To336(MagicMock()).migrate_wingman({}) == {}


def only_telemetry(wingman, log=False, telemetry=True):
    migration = Migration335To336(MagicMock())
    migration.migrate_settings(old={"sc_gamelog": {"enabled": log}, "sc_telemetry": {"enabled": telemetry}})
    skills = migration.migrate_wingman(wingman).get("skills") or []
    return {p["id"]: p["value"] for s in skills for p in s.get("custom_properties") or []}


def test_arrivals_heard_without_the_game_log_stay_on():
    never_saved = {"discoverable_skills": ["ScGameEvents"], "skills": None}
    saved = {"skills": [{"module": "skills.sc_game_events.main", "custom_properties": [
        {"id": "source_location", "value": "log"}, {"id": "react_location", "value": False}, {"id": "react_tm_jurisdiction", "value": False}]}]}

    assert only_telemetry(never_saved)["react_tm_location"] is True
    values = only_telemetry(saved)
    assert values["react_tm_location"] is True and values["react_tm_jurisdiction"] is False


def test_others_get_no_entry_for_a_skill_they_never_set_up():
    assert only_telemetry({"discoverable_skills": ["ScGameEvents"]}, log=True) == {}
    assert only_telemetry({"discoverable_skills": ["ScGameEvents"]}, telemetry=False) == {}
    assert only_telemetry({"discoverable_skills": []}) == {}


SHIPPED = next(s for s in template("mcp.template.yaml")["servers"] if s["name"] == "wingman_starhead")
AS_335 = {**SHIPPED, "description": OLD_DESCRIPTION, "discovery_keywords": OLD_KEYWORDS}


def migrate_servers(*servers):
    return Migration335To336(MagicMock()).migrate_mcp({"servers": deepcopy(list(servers))}, {})["servers"]


def test_new_and_existing_users_get_the_same_text():
    other = {"name": "mine", "description": OLD_DESCRIPTION, "discovery_keywords": OLD_KEYWORDS}

    assert migrate_servers(other, AS_335) == [other, SHIPPED]


def test_what_the_user_wrote_stays():
    own_text = {**AS_335, "description": "Everything about ship parts."}
    own_keywords = {**AS_335, "discovery_keywords": ["mining laser"]}

    assert migrate_servers(own_text) == [{**SHIPPED, "description": own_text["description"]}]
    assert migrate_servers(own_keywords) == [{**SHIPPED, "discovery_keywords": ["mining laser"]}]


def test_an_mcp_yaml_without_servers_is_left_alone():
    assert Migration335To336(MagicMock()).migrate_mcp({"servers": None}, {}) == {"servers": None}
