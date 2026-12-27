"""Two skill folders with the same `name`: a new version of a community skill
unpacked next to the old one (#597).

Wingmen know a skill by its name, so only one copy can be meant. Core used to
load both, and removing one switched the skill off everywhere. Now both are
listed, one runs, and removing one leaves the other in its place.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import services.config_service as cs_module
from api.interface import ConfigDirInfo, WingmanConfigFileInfo
from services import module_manager
from services.config_service import ConfigService
from services.module_manager import ModuleManager
from services.skill_catalog import SkillCatalog
from services.wingman_skill_manager import WingmanSkillManager
from tests.support import read_yaml, write_yaml


@pytest.fixture
def skills_root(tmp_path, monkeypatch):
    bundled, custom = tmp_path / "bundled", tmp_path / "custom"
    bundled.mkdir()
    custom.mkdir()
    monkeypatch.setattr(module_manager, "get_bundled_skills_dir", lambda: str(bundled))
    monkeypatch.setattr(module_manager, "get_custom_skills_dir", lambda: str(custom))
    monkeypatch.setattr(module_manager, "SKILLS_DIR", str(bundled))
    monkeypatch.setattr(
        ModuleManager, "_get_untracked_skill_folders", staticmethod(lambda _d: set())
    )
    monkeypatch.setattr(SkillCatalog, "_instance", None)
    return SimpleNamespace(bundled=bundled, custom=custom)


def add_skill(root, folder, module_folder=None, name="ZzzRadio", **overrides):
    (root / folder).mkdir()
    write_yaml(
        str(root / folder / "default_config.yaml"),
        {
            "module": f"skills.{module_folder or folder}.main",
            "name": name,
            "api_version": 3,
            "display_name": name,
            "description": {"en": folder},
            **overrides,
        },
    )
    (root / folder / "main.py").write_text(f"class {name}:\n    came_from = {folder!r}\n")


def listed():
    return {skill.folder_name: skill.duplicate_of for skill in ModuleManager.read_available_skills()}


def loaded(monkeypatch, enabled=("ZzzRadio",)):
    """The folders whose skills a Wingman loads on start."""
    manager = WingmanSkillManager(
        MagicMock(), SimpleNamespace(skills=None, discoverable_skills=list(enabled)), MagicMock(), MagicMock()
    )
    started = []

    def instantiate(config):
        started.append(config.description.en)
        return SimpleNamespace(config=config, name=config.name)

    async def prepare(skill):
        pass

    monkeypatch.setattr(manager, "_instantiate_skill", instantiate)
    monkeypatch.setattr(manager, "prepare_skill", prepare)
    assert asyncio.run(manager.init_skills()) == []
    return started, manager


# ── which copy runs ────────────────────────────────────────────────────


def test_both_copies_are_listed_and_one_runs(skills_root, monkeypatch):
    """Core loads the code from the folder `module` names, so that copy it is,
    whatever the other one's version."""
    add_skill(skills_root.custom, "zzz_radio", version="1.0.0")
    add_skill(skills_root.custom, "a_new_radio", module_folder="zzz_radio", version="2.0.0")
    SkillCatalog().scan()

    assert listed() == {"zzz_radio": None, "a_new_radio": "zzz_radio"}
    assert loaded(monkeypatch)[0] == ["zzz_radio"]


def test_of_two_complete_copies_the_newer_one_runs(skills_root, monkeypatch):
    add_skill(skills_root.custom, "zzz_radio", version="1.9.0")
    add_skill(skills_root.custom, "zzz_radio_2", version="1.10.0")
    SkillCatalog().scan()

    assert listed() == {"zzz_radio": "zzz_radio_2", "zzz_radio_2": None}
    assert loaded(monkeypatch)[0] == ["zzz_radio_2"]


def test_a_copy_that_cannot_run_does_not_stand_in_the_way(skills_root, monkeypatch):
    """The old copy is from before v3. It must not take the new one along when
    Core switches incompatible skills off."""
    add_skill(skills_root.custom, "zzz_radio", version="9.0.0", api_version=None)
    add_skill(skills_root.custom, "zzz_radio_2", version="1.0.0")
    catalog = SkillCatalog()
    catalog.scan()

    assert listed() == {"zzz_radio": "zzz_radio_2", "zzz_radio_2": None}
    assert loaded(monkeypatch)[0] == ["zzz_radio_2"]
    assert catalog.ineligible_skill_names() == set()
    # The client shows verdicts by name: only the running copy has one.
    assert [(r["skill"], r["outcome"]) for r in catalog.current_records()] == [("ZzzRadio", "ok")]


def test_a_custom_copy_runs_instead_of_the_bundled_skill(skills_root, monkeypatch):
    add_skill(skills_root.bundled, "zzz_radio", version="2.0.0")
    add_skill(skills_root.custom, "my_radio", version="1.0.0")
    SkillCatalog().scan()

    assert listed() == {"zzz_radio": "my_radio", "my_radio": None}
    assert loaded(monkeypatch)[0] == ["my_radio"]


def test_switching_on_starts_the_copy_that_runs(skills_root, monkeypatch):
    add_skill(skills_root.custom, "a_new_radio", module_folder="zzz_radio")
    add_skill(skills_root.custom, "zzz_radio")
    SkillCatalog().scan()
    started, manager = loaded(monkeypatch, enabled=[])

    assert asyncio.run(manager.enable_skill("ZzzRadio"))[0]

    assert started == ["zzz_radio"]


def test_skills_with_names_of_their_own_are_no_copies(skills_root):
    add_skill(skills_root.custom, "zzz_radio")
    add_skill(skills_root.custom, "zzz_lamp", name="ZzzLamp")
    SkillCatalog().scan()

    assert listed() == {"zzz_radio": None, "zzz_lamp": None}


# ── removing one of them ───────────────────────────────────────────────


@pytest.fixture
def install(skills_root, boot_config_manager, monkeypatch):
    """A Wingman with the skill switched on, a setting of its own, and the
    service that removes skills."""
    import services.config_manager as cm_module

    custom = lambda: str(skills_root.custom)  # noqa: E731
    monkeypatch.setattr(cm_module, "get_custom_skills_dir", custom)
    monkeypatch.setattr(cs_module, "get_custom_skills_dir", custom)
    config_manager = boot_config_manager()

    volume = {"id": "volume", "name": "Volume", "property_type": "string", "value": "low", "required": False}
    config_dir = ConfigDirInfo(name="General", directory="General", is_default=False, is_deleted=False)
    wingman_yaml = f"{config_manager.config_dir}/General/Clippy.yaml"

    def add(folder, **kwargs):
        add_skill(skills_root.custom, folder, custom_properties=[volume], **kwargs)

    def switch_on(module_folder):
        content = read_yaml(wingman_yaml)
        content["discoverable_skills"] = ["ZzzRadio"]
        content["skills"] = [
            {
                "module": f"skills.{module_folder}.main",
                "name": "ZzzRadio",
                "display_name": "ZzzRadio",
                "custom_properties": [{**volume, "value": "loud"}],
            }
        ]
        write_yaml(wingman_yaml, content)
        SkillCatalog().scan()

    def uninstall(folder, wingmen=()):
        service = ConfigService.__new__(ConfigService)
        service.config_manager = config_manager
        service.printr = MagicMock()
        service.source_name = "test"
        service.tower = SimpleNamespace(wingmen=list(wingmen))
        asyncio.run(service.uninstall_skill(folder))

    def saved():
        content = read_yaml(wingman_yaml)
        return (
            content.get("discoverable_skills"),
            [p["value"] for s in content.get("skills") or [] for p in s["custom_properties"]],
        )

    assert config_dir.name in [c.name for c in config_manager.get_config_dirs()]
    return SimpleNamespace(add=add, switch_on=switch_on, uninstall=uninstall, saved=saved, custom=skills_root.custom)


class RunningWingman:
    """Which switches Core moves on a Wingman that runs the skill."""

    name = "Clippy"

    def __init__(self):
        self.skills = [SimpleNamespace(config=SimpleNamespace(name="ZzzRadio"))]
        self.calls = []

    async def disable_skill(self, name):
        self.calls.append(("off", name))
        return True, ""

    async def enable_skill(self, name):
        self.calls.append(("on", name))
        return True, ""


def test_removing_the_copy_that_does_not_run_changes_nothing_else(install):
    install.add("zzz_radio")
    install.add("a_new_radio", module_folder="zzz_radio")
    install.switch_on("zzz_radio")
    wingman = RunningWingman()

    install.uninstall("a_new_radio", [wingman])

    assert [folder.name for folder in install.custom.iterdir()] == ["zzz_radio"]
    assert install.saved() == (["ZzzRadio"], ["loud"])
    assert wingman.calls == []


def test_removing_the_running_copy_puts_the_other_in_its_place(install):
    """The update of a community skill: the new version was unpacked into a
    folder of its own, the old one is removed. The new one only finds its code
    in the folder its `module` names."""
    install.add("zzz_radio", version="1.0.0")
    install.add("zzz_radio-2.0", module_folder="zzz_radio", version="2.0.0")
    install.switch_on("zzz_radio")
    wingman = RunningWingman()

    install.uninstall("zzz_radio", [wingman])

    assert [folder.name for folder in install.custom.iterdir()] == ["zzz_radio"]
    assert "2.0" in (install.custom / "zzz_radio" / "main.py").read_text()
    assert install.saved() == (["ZzzRadio"], ["loud"])
    assert wingman.calls == [("off", "ZzzRadio"), ("on", "ZzzRadio")]
    assert SkillCatalog().is_eligible("zzz_radio")
    assert listed() == {"zzz_radio": None}


def test_removing_the_only_copy_removes_it_everywhere(install):
    install.add("zzz_radio")
    install.switch_on("zzz_radio")
    wingman = RunningWingman()

    install.uninstall("zzz_radio", [wingman])

    assert list(install.custom.iterdir()) == []
    assert not install.saved()[0]
    assert install.saved()[1] == []
    assert wingman.calls == [("off", "ZzzRadio")]


# ── the list the client shows ──────────────────────────────────────────


def test_only_the_running_copy_shows_as_switched_on(skills_root):
    add_skill(skills_root.custom, "zzz_radio")
    add_skill(skills_root.custom, "a_new_radio", module_folder="zzz_radio")
    SkillCatalog().scan()
    service = ConfigService.__new__(ConfigService)
    service.printr = MagicMock()
    service.config_manager = MagicMock()
    wingman_file = WingmanConfigFileInfo(
        name="Clippy", file="Clippy.yaml", is_deleted=False, avatar=""
    )
    service.config_manager.get_wingmen_configs.return_value = [wingman_file]
    service.config_manager.load_wingman_config.return_value = SimpleNamespace(
        discoverable_skills=["ZzzRadio"]
    )

    states = asyncio.run(service.get_wingman_skills("General", "Clippy"))

    assert {s.skill.folder_name: s.is_enabled for s in states} == {
        "zzz_radio": True,
        "a_new_radio": False,
    }
