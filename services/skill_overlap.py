"""Reaction switches that are on for more than one Wingman of a config.

A skill like Star Citizen Events reacts on every Wingman that has it, each by itself: a switch on for the
Computer and for ATC makes both of them speak. That can be meant (some events for one, others for the other),
so it is not refused; the client shows which switches are on twice. A skill asks for this with `event_switches`
in its manifest. A switch counts only where it can fire: the skill is on for the Wingman, the master switch is
on, the switch's group is on and the services the group needs run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

from api.interface import SharedEventSwitch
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


def find_shared_switches(config_manager: "ConfigManager", config_name: str, skill_name: str) -> list[SharedEventSwitch]:
    skill = next((s for s in ModuleManager.read_available_skills() if s.name == skill_name), None)
    config_dir = config_manager.get_config_dir(config_name)
    if not skill or not skill.config.event_switches or not config_dir:
        return []
    on = services_on(config_manager.settings_config)
    per_wingman = {}
    for wingman_file in config_manager.get_wingmen_configs(config_dir):
        if wingman_file.is_deleted:
            continue
        try:
            wingman = config_manager.load_wingman_config(config_dir=config_dir, wingman_file=wingman_file)
        except Exception:
            continue
        if wingman.disabled or skill_name not in (wingman.discoverable_skills or []):
            continue
        per_wingman[wingman_file.name] = active_switches(skill.config, _values(skill.config, wingman.skills), on)
    return shared_switches(per_wingman, skill.config)
