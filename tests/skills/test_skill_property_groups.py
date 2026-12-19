"""A skill groups its settings in the UI with `property_groups` in its manifest.

Groups only change how the settings look, so a mistake in them must never cost
the skill: a broken group is left out and its settings are shown ungrouped. The
group of a setting comes from the manifest alone, also for a Wingman saved
before the skill had groups.
"""

from unittest.mock import MagicMock

from api.interface import SkillConfig
from services.config_manager import ConfigManager
from services.skill_catalog import property_group_problems


def manifest(groups, props):
    return {
        "module": "skills.grouped.main",
        "name": "Grouped",
        "display_name": "Grouped",
        "description": {"en": "A fake skill."},
        "property_groups": groups,
        "custom_properties": props,
    }


def prop(prop_id, group=None):
    entry = {"id": prop_id, "name": prop_id, "value": True, "property_type": "boolean"}
    if group is not None:
        entry["group"] = group
    return entry


def test_groups_keep_the_order_of_the_manifest():
    config = SkillConfig(
        **manifest(
            [
                {"id": "combat", "name": "Combat", "hint": "In a fight.", "toggle": "combat_on"},
                {"id": "body", "name": "Body"},
            ],
            [prop("hunger", "body"), prop("combat_on", "combat"), prop("limit")],
        )
    )

    assert [(g.id, g.name, g.hint, g.toggle) for g in config.property_groups] == [
        ("combat", "Combat", "In a fight.", "combat_on"),
        ("body", "Body", None, None),
    ]
    assert [p.group for p in config.custom_properties] == ["body", "combat", None]
    assert property_group_problems(config) == []


def test_broken_groups_are_left_out_instead_of_failing_the_skill():
    config = SkillConfig(
        **manifest(
            [
                {"id": "combat", "name": "Combat"},
                {"id": "nameless"},
                {"name": "No id"},
                "just a string",
                {"id": "combat", "name": "Second combat"},
                {"id": "body", "name": "Body", "hint": ["not", "text"], "toggle": 5},
            ],
            [prop("shields", "combat")],
        )
    )

    assert [(g.id, g.name, g.hint, g.toggle) for g in config.property_groups] == [
        ("combat", "Combat", None, None),
        ("body", "Body", None, None),
    ]


def test_groups_that_are_no_list_mean_no_groups():
    config = SkillConfig(**manifest({"combat": "Combat"}, [prop("shields", "combat")]))

    assert config.property_groups is None


def test_a_group_that_is_no_text_shows_the_setting_ungrouped():
    config = SkillConfig(**manifest(None, [prop("shields", 5), prop("hull", ["a"]), prop("fuel", "")]))

    assert [p.group for p in config.custom_properties] == [None, None, None]


def test_settings_in_a_group_the_skill_does_not_define_are_reported():
    config = SkillConfig(
        **manifest(
            [{"id": "combat", "name": "Combat"}, {"id": "nameless"}],
            [prop("shields", "combat"), prop("hunger", "nameless"), prop("fuel", "typo")],
        )
    )

    problems = property_group_problems(config)

    assert len(problems) == 2
    assert "'hunger'" in problems[0] and "'nameless'" in problems[0]
    assert "'fuel'" in problems[1] and "'typo'" in problems[1]


def test_a_switch_that_is_no_boolean_setting_is_reported():
    limit = prop("limit", "combat") | {"property_type": "number", "value": 3}
    config = SkillConfig(
        **manifest(
            [
                {"id": "combat", "name": "Combat", "toggle": "limit"},
                {"id": "body", "name": "Body", "toggle": "gone"},
                {"id": "flight", "name": "Flight", "toggle": "flight_on"},
            ],
            [limit, prop("flight_on", "flight")],
        )
    )

    problems = property_group_problems(config)

    assert len(problems) == 2
    assert "'combat'" in problems[0] and "'limit'" in problems[0]
    assert "'body'" in problems[1] and "'gone'" in problems[1]


def test_a_saved_wingman_gets_the_group_from_the_manifest():
    """Saved before the skill had groups: the stored entries have none."""
    manager = ConfigManager.__new__(ConfigManager)
    manager.printr = MagicMock()
    default = manifest(
        [{"id": "combat", "name": "Combat"}],
        [prop("shields", "combat"), prop("hull", "combat")],
    )
    saved = {
        "module": "skills.grouped.main",
        "custom_properties": [
            {"id": "shields", "value": False},
            # Older configs stored the whole property.
            {"id": "hull", "name": "Hull", "value": False, "property_type": "boolean"},
        ],
    }

    merged = SkillConfig(**manager._ConfigManager__deep_merge(default, saved))

    assert [(p.id, p.value, p.group) for p in merged.custom_properties] == [
        ("shields", False, "combat"),
        ("hull", False, "combat"),
    ]
    assert [g.id for g in merged.property_groups] == ["combat"]


def test_a_group_keeps_the_services_it_requires_and_drops_unknown_ones():
    config = SkillConfig(
        **manifest(
            [
                {"id": "log", "name": "Log", "requires": ["sc_gamelog"]},
                {"id": "both", "name": "Both", "requires": ["sc_gamelog", "sc_telemetry", "time_machine"]},
                {"id": "none", "name": "None", "requires": ["time_machine"]},
            ],
            [prop("a", "log"), prop("b", "both"), prop("c", "none")],
        )
    )
    requires = {g.id: [r.value for r in g.requires] if g.requires else None for g in config.property_groups}
    assert requires == {"log": ["sc_gamelog"], "both": ["sc_gamelog", "sc_telemetry"], "none": None}
    # Round trip, as when Core hands a config on: the services stay.
    again = SkillConfig(**config.model_dump())
    assert [r.value for r in again.property_groups[1].requires] == ["sc_gamelog", "sc_telemetry"]


def test_a_saved_wingman_gets_the_services_of_its_groups_from_the_manifest():
    """A Wingman saved before groups named services stores only values: the services come from the manifest,
    so no migration is needed when a skill starts to name them."""
    manager = ConfigManager.__new__(ConfigManager)
    manager.printr = MagicMock()
    default = manifest(
        [{"id": "missions", "name": "Missions", "requires": ["sc_gamelog"]}],
        [prop("react_mission", "missions")],
    )
    saved = {"module": "skills.grouped.main", "custom_properties": [{"id": "react_mission", "value": False}]}

    merged = SkillConfig(**manager._ConfigManager__deep_merge(default, saved))

    assert [r.value for r in merged.property_groups[0].requires] == ["sc_gamelog"]
    assert merged.custom_properties[0].group == "missions" and merged.custom_properties[0].value is False
