"""A skill that reacts on every Wingman by itself: the client warns about switches that are on for two."""

from api.interface import SkillConfig
from services.skill_overlap import active_switches, shared_switches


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
