"""A skill that reacts on every Wingman by itself: the client warns about switches that are on for two."""

from types import SimpleNamespace

import pytest

from api.enums import SkillRequirement
from api.interface import SkillConfig, WingmanConfigFileInfo
from services import skill_overlap
from services.skill_overlap import active_switches, find_event_wingmen, find_shared_switches, shared_switches


def manifest():
    def switch(prop_id, group, value=True):
        return {"id": prop_id, "name": prop_id.title(), "value": value, "property_type": "boolean", "group": group}

    return SkillConfig(
        module="skills.events.main",
        name="Events",
        display_name="Events",
        description={"en": "A fake skill."},
        event_switches={"master": "speak"},
        property_groups=[
            {"id": "combat", "name": "Combat", "toggle": "combat_on", "requires": ["sc_telemetry"]},
            {"id": "missions", "name": "Missions", "toggle": "missions_on", "requires": ["sc_gamelog"]},
        ],
        custom_properties=[
            {"id": "speak", "name": "Speak", "value": True, "property_type": "boolean"},
            switch("combat_on", "combat"),
            switch("shields", "combat"),
            switch("hits", "combat", value=False),
            switch("missions_on", "missions"),
            switch("accepted", "missions"),
        ],
    )


BOTH_ON = {"sc_gamelog": True, "sc_telemetry": True}


def values(**changed):
    base = {p.id: p.value for p in manifest().custom_properties}
    return {**base, **changed}


def test_a_switch_fires_only_with_its_group_its_service_and_the_master_on():
    skill = manifest()
    assert active_switches(skill, values(), BOTH_ON) == {"shields", "accepted"}
    assert active_switches(skill, values(combat_on=False), BOTH_ON) == {"accepted"}
    assert active_switches(skill, values(), {"sc_gamelog": True, "sc_telemetry": False}) == {"accepted"}
    assert active_switches(skill, values(speak=False), BOTH_ON) == set()


def test_switches_on_for_two_wingmen_are_shared_in_manifest_order():
    skill = manifest()
    shared = shared_switches(
        {
            "Computer": active_switches(skill, values(), BOTH_ON),
            # Missions for ATC only: meant, not shared.
            "ATC": active_switches(skill, values(combat_on=False), BOTH_ON),
            "Mine": active_switches(skill, values(missions_on=False), BOTH_ON),
        },
        skill,
    )
    assert [(s.property_id, s.group, s.wingmen) for s in shared] == [
        ("shields", "Combat", ["Computer", "Mine"]),
        ("accepted", "Missions", ["ATC", "Computer"]),
    ]


def test_a_skill_without_event_switches_never_warns():
    skill = manifest()
    skill.event_switches = None
    assert active_switches(skill, values(), BOTH_ON) == set()


@pytest.fixture
def config(monkeypatch):
    """A config with the Wingmen given as {name: (disabled, skill on, changed settings)}."""

    def build(wingmen, on=BOTH_ON):
        skill = manifest()
        monkeypatch.setattr(
            skill_overlap.ModuleManager,
            "read_available_skills",
            staticmethod(lambda: [SimpleNamespace(duplicate_of=None, name="Events", config=skill)]),
        )
        monkeypatch.setattr(skill_overlap, "services_on", lambda settings: on)

        def load(config_dir, wingman_file):
            disabled, skill_on, changed = wingmen[wingman_file.name]
            saved = [SimpleNamespace(id=key, value=value) for key, value in changed.items()]
            return SimpleNamespace(
                disabled=disabled,
                discoverable_skills=["Events"] if skill_on else [],
                skills=[SimpleNamespace(module=skill.module, custom_properties=saved)],
            )

        return SimpleNamespace(
            settings_config=None,
            get_config_dir=lambda name: name,
            get_wingmen_configs=lambda config_dir: [
                WingmanConfigFileInfo(name=name, file=f"{name}.yaml", is_deleted=False, avatar="") for name in wingmen
            ],
            load_wingman_config=load,
        )

    return build


def test_each_active_wingman_says_which_services_it_speaks_about(config):
    manager = config(
        {
            "Computer": (False, True, {}),
            "LogOnly": (False, True, {"combat_on": False}),
            "Silent": (False, True, {"speak": False}),
            "Without": (False, False, {}),
            "SwitchedOff": (True, True, {}),
        }
    )
    found = find_event_wingmen(manager, "Star Citizen", "Events")
    assert [(w.wingman_file.name, w.enabled, set(w.reacts_to)) for w in found] == [
        ("Computer", True, {SkillRequirement.SC_TELEMETRY, SkillRequirement.SC_GAMELOG}),
        ("LogOnly", True, {SkillRequirement.SC_GAMELOG}),
        ("Silent", True, set()),
        ("Without", False, set()),
    ]


def test_nobody_reacts_to_a_service_that_does_not_run(config):
    manager = config({"Computer": (False, True, {})}, on={"sc_gamelog": True, "sc_telemetry": False})
    (computer,) = find_event_wingmen(manager, "Star Citizen", "Events")
    assert computer.reacts_to == [SkillRequirement.SC_GAMELOG]


def test_a_wingman_switched_off_or_without_the_skill_shares_nothing(config):
    manager = config(
        {
            "Computer": (False, True, {}),
            "Without": (False, False, {}),
            "SwitchedOff": (True, True, {}),
        }
    )
    assert find_shared_switches(manager, "Star Citizen", "Events") == []
