"""Which Wingmen of a config react to a skill's events, and the reaction switches on for more than one.

A skill like Star Citizen Events reacts on every Wingman that has it, each by itself: a switch on for the
Computer and for ATC makes both of them speak. That can be meant (some events for one, others for the other),
so it is not refused; the client shows which switches are on twice. A skill asks for this with `event_switches`
in its manifest. A switch counts only where it can fire: the skill is on for the Wingman, the master switch is
on, the switch's group is on and the services the group needs run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

from api.enums import SkillRequirement
from api.interface import EventSkillWingman, SharedEventSwitch
from services.module_manager import ModuleManager

if TYPE_CHECKING:
    from services.config_manager import ConfigManager


def services_on(settings) -> dict[str, bool]:
    from services.star_citizen.setup import log_reader_on, telemetry_on

    hud = getattr(settings, "hud_server", None)
    return {
        "sc_gamelog": log_reader_on(settings),
        "sc_telemetry": telemetry_on(settings),
        "hud_server": bool(hud and hud.enabled),
    }


def active_switches(manifest, values: dict, on: dict[str, bool]) -> set[str]:
    """The switches of one Wingman that can fire: `values` are its settings, defaults filled in."""
    marker = manifest.event_switches
    if marker is None:
        return set()
    if marker.master and values.get(marker.master) is False:
        return set()
    active = set()
    for group in manifest.property_groups or []:
        if not group.toggle or values.get(group.toggle) is not True:
            continue
        if any(not on.get(getattr(r, "value", r), True) for r in group.requires or []):
            continue
        for prop in manifest.custom_properties or []:
            if prop.group != group.id or prop.id == group.toggle:
                continue
            if getattr(prop.property_type, "value", prop.property_type) == "boolean" and values.get(prop.id) is True:
                active.add(prop.id)
    return active


def shared_switches(per_wingman: dict[str, set[str]], manifest) -> list[SharedEventSwitch]:
    """The switches active for two Wingmen or more, in the order of the manifest."""
    groups = {group.id: group.name for group in manifest.property_groups or []}
    shared = []
    for prop in manifest.custom_properties or []:
        wingmen = sorted(name for name, active in per_wingman.items() if prop.id in active)
        if len(wingmen) > 1:
            shared.append(
                SharedEventSwitch(property_id=prop.id, name=prop.name, group=groups.get(prop.group), wingmen=wingmen)
            )
    return shared


def _values(manifest, saved_skills: Iterable) -> dict:
    values = {prop.id: prop.value for prop in manifest.custom_properties or []}
    for skill in saved_skills or []:
        if getattr(skill, "module", None) != manifest.module:
            continue
        for prop in skill.custom_properties or []:
            values[prop.id] = prop.value
    return values


def reacting_services(manifest, active: set[str]) -> list[SkillRequirement]:
    """The services whose events the active switches speak about, in the order of the manifest's groups."""
    group_of = {prop.id: prop.group for prop in manifest.custom_properties or []}
    active_groups = {group_of.get(prop_id) for prop_id in active}
    services = []
    for group in manifest.property_groups or []:
        if group.id in active_groups:
            services += [r for r in group.requires or [] if r not in services]
    return services


def _event_skill(skill_name: str):
    skills = ModuleManager.read_available_skills()
    skill = next((s for s in skills if s.name == skill_name and not s.duplicate_of), None)
    return skill if skill and skill.config.event_switches else None


def _active_wingmen(config_manager: "ConfigManager", config_name: str):
    """Every Wingman of the config that is not switched off, as its file and its config."""
    config_dir = config_manager.get_config_dir(config_name)
    if not config_dir:
        return
    for wingman_file in config_manager.get_wingmen_configs(config_dir):
        if wingman_file.is_deleted:
            continue
        try:
            wingman = config_manager.load_wingman_config(config_dir=config_dir, wingman_file=wingman_file)
        except Exception:
            continue
        if not wingman.disabled:
            yield wingman_file, wingman


def find_shared_switches(config_manager: "ConfigManager", config_name: str, skill_name: str) -> list[SharedEventSwitch]:
    skill = _event_skill(skill_name)
    if not skill:
        return []
    on = services_on(config_manager.settings_config)
    per_wingman = {
        wingman_file.name: active_switches(skill.config, _values(skill.config, wingman.skills), on)
        for wingman_file, wingman in _active_wingmen(config_manager, config_name)
        if skill_name in (wingman.discoverable_skills or [])
    }
    return shared_switches(per_wingman, skill.config)


def find_event_wingmen(config_manager: "ConfigManager", config_name: str, skill_name: str) -> list[EventSkillWingman]:
    """The Wingmen that could react with the skill, and which services' events each reacts to now. None that
    reacts to a service means its events pass in silence."""
    skill = _event_skill(skill_name)
    if not skill:
        return []
    on = services_on(config_manager.settings_config)
    wingmen = []
    for wingman_file, wingman in _active_wingmen(config_manager, config_name):
        enabled = skill_name in (wingman.discoverable_skills or [])
        active = active_switches(skill.config, _values(skill.config, wingman.skills), on) if enabled else set()
        wingmen.append(
            EventSkillWingman(
                wingman_file=wingman_file, enabled=enabled, reacts_to=reacting_services(skill.config, active)
            )
        )
    return wingmen
