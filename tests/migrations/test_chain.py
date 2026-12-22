"""The migration chain as a whole: an old config folder goes in, the current
version comes out, and nothing of the user's is lost on the way.

Bugs these tests pin:

* A packaged 3.1.5 build lacked a module one step needed. The broken chain was
  noticed only mid-migration, after configs in the new version had already
  been deleted, and the run still logged "Migration completed successfully".
* Multi-step chains discarded every intermediate step's settings.yaml: the
  final step validated the original old file against the current schema,
  failed, and reset the user's settings to the templates.
* The `.migration` marker was written before the 3.1.4 conversion finished, so
  a crash in between stranded the legacy folders for good.
"""

import os
import shutil
import time
from os import listdir, makedirs, path

import pytest
import yaml

from tests.support import (
    TEMPLATES,
    VERSION_DIR,
    boot_and_migrate,
    config_names,
    make_old_version,
    migration_service,
    read_yaml,
    write_yaml,
)

OLD_VERSION_DIR = "3_1_3"


def break_chain(service):
    """What a packaged build without migration_313_to_314 looks like."""
    service.migrations = [m for m in service.migrations if m[0] != "3_1_3"]


# ── the chain is checked before anything is touched ────────────────────


def test_a_step_past_this_cores_version_waits_for_the_version_bump(
    users_dir, boot_config_manager, monkeypatch
):
    import services.config_migration_service as module

    monkeypatch.setattr(module, "LOCAL_VERSION", "3.2.7")
    service = migration_service(boot_config_manager())

    assert service.latest_version == "3_2_7"
    assert [(old, new) for old, new, _ in service.waiting_migrations][0] == ("3_2_7", "3_2_8")


def test_a_broken_chain_aborts_before_deleting_anything(users_dir, boot_config_manager):
    make_old_version(
        users_dir,
        OLD_VERSION_DIR,
        {
            "_Star Citizen": {"Computer.yaml": None, "ATC.yaml": None},
            "General": {"Clippy.yaml": None},
        },
    )
    service = migration_service(boot_config_manager())
    before = config_names(users_dir)
    assert "Star Citizen" in before  # templates restored on boot

    break_chain(service)
    service.migrate_to_latest()

    assert config_names(users_dir) == before
    assert not path.exists(path.join(users_dir, VERSION_DIR, "configs", ".migration"))
    assert "Migration completed successfully" not in service.log_message
    assert "No complete migration path" in service.log_message
    old_configs = path.join(users_dir, OLD_VERSION_DIR, "configs")
    assert {"_Star Citizen", "General"} <= set(listdir(old_configs))


def test_the_next_start_with_a_complete_chain_recovers(users_dir, boot_config_manager):
    make_old_version(
        users_dir,
        OLD_VERSION_DIR,
        {
            "_Star Citizen": {"Computer.yaml": None, "ATC.yaml": None},
            "My Game": {"Computer.yaml": read_yaml(path.join(TEMPLATES, "Star Citizen", "Computer.template.yaml"))},
        },
    )
    broken = migration_service(boot_config_manager())
    break_chain(broken)
    broken.migrate_to_latest()

    _, fixed = boot_and_migrate(boot_config_manager)

    assert {"My Game", "Star Citizen"} <= set(config_names(users_dir))
    assert path.exists(path.join(users_dir, VERSION_DIR, "configs", ".migration"))
    assert "Migration completed successfully" in fixed.log_message


# ── which old version is the source ────────────────────────────────────


def test_an_interrupted_folder_does_not_hide_a_completed_one(users_dir, boot_config_manager):
    """A version folder without the marker is what a broken update left
    behind. It must not shadow an older, completed version."""
    make_old_version(users_dir, OLD_VERSION_DIR, {"Star Citizen": {"Computer.yaml": None}})
    makedirs(path.join(users_dir, "3_1_4", "configs"))

    service = migration_service(boot_config_manager())

    assert service.find_latest_migratable_version(users_dir) == OLD_VERSION_DIR


def test_an_interrupted_folder_is_used_when_it_is_all_there_is(users_dir, boot_config_manager):
    makedirs(path.join(users_dir, "3_1_4", "configs"))

    service = migration_service(boot_config_manager())

    assert service.find_latest_migratable_version(users_dir) == "3_1_4"


def _worked_with(users_dir, version, days_ago, debug_mode=True):
    """A version that was set up a month ago and whose settings the user changed `days_ago`."""
    configs = make_old_version(users_dir, version, {"Star Citizen": {"Computer.yaml": None}})
    settings = read_yaml(path.join(configs, "settings.yaml"))
    settings["debug_mode"] = debug_mode
    write_yaml(path.join(configs, "settings.yaml"), settings)
    now = time.time()
    for folder, _, files in os.walk(configs):
        for name in files:
            os.utime(path.join(folder, name), (now, now - 30 * 86400))
    if days_ago is not None:
        os.utime(path.join(configs, "settings.yaml"), (now, now - days_ago * 86400))
    return configs


def _contents(folder):
    found = {}
    for root, _, files in os.walk(folder):
        for name in files:
            with open(path.join(root, name), "rb") as stream:
                found[path.relpath(path.join(root, name), folder)] = stream.read()
    return found


def test_going_back_to_an_older_version_ignores_the_newer_configs(users_dir, boot_config_manager):
    """The newer folder was taken as the source, no step leads back from it, and the user got fresh settings."""
    newer = _worked_with(users_dir, "99_0_0", days_ago=0, debug_mode=False)
    _worked_with(users_dir, "3_1_4", days_ago=5)
    before = _contents(newer)

    _, service = boot_and_migrate(boot_config_manager)

    assert "Migration completed successfully" in service.log_message
    assert read_yaml(path.join(users_dir, VERSION_DIR, "configs", "settings.yaml"))["debug_mode"] is True
    assert _contents(newer) == before


def test_only_newer_configs_are_a_fresh_start(users_dir, boot_config_manager):
    _worked_with(users_dir, "99_0_0", days_ago=0)
    _, service = boot_and_migrate(boot_config_manager)
    assert "No complete migration path" not in service.log_message
    assert path.exists(path.join(users_dir, VERSION_DIR, "configs", ".migration"))


def test_the_next_update_goes_on_from_the_configs_changed_last(users_dir, boot_config_manager):
    """Tried 3.2.10, went back to 3.2.9 and worked there: the update must not bring the abandoned configs back."""
    abandoned = _worked_with(users_dir, "3_2_10", days_ago=20, debug_mode=False)
    before = _contents(abandoned)
    _worked_with(users_dir, "3_2_9", days_ago=1)

    boot_and_migrate(boot_config_manager)

    assert read_yaml(path.join(users_dir, VERSION_DIR, "configs", "settings.yaml"))["debug_mode"] is True
    # The way up passes 3.2.10. Its configs are still there as they were.
    assert _contents(abandoned) == before
    assert {d for d in listdir(users_dir) if d[0].isdigit()} == {"3_2_10", "3_2_9", VERSION_DIR}


@pytest.mark.parametrize("killed", [False, True])
def test_a_crash_on_the_way_brings_the_passed_version_back(users_dir, boot_config_manager, monkeypatch, killed):
    abandoned = _worked_with(users_dir, "3_2_10", days_ago=20, debug_mode=False)
    before = _contents(abandoned)
    _worked_with(users_dir, "3_2_9", days_ago=1)
    from services.config_migration_service import ConfigMigrationService as Service
    from services.migrations.migration_3211_to_3212 import Migration3211To3212

    execute, bring_back = Migration3211To3212.execute, Service._bring_back

    def crash(self):
        raise OSError("simulated crash")

    monkeypatch.setattr(Migration3211To3212, "execute", crash)
    if killed:  # Nothing runs any more after the crash.
        monkeypatch.setattr(Service, "_bring_back", lambda self: None)
    with pytest.raises(OSError):
        boot_and_migrate(boot_config_manager)

    monkeypatch.setattr(Migration3211To3212, "execute", execute)
    monkeypatch.setattr(Service, "_bring_back", bring_back)
    boot_and_migrate(boot_config_manager)

    assert read_yaml(path.join(users_dir, VERSION_DIR, "configs", "settings.yaml"))["debug_mode"] is True
    assert _contents(abandoned) == before


def test_a_look_at_an_older_version_changes_nothing(users_dir, boot_config_manager):
    _worked_with(users_dir, "3_2_10", days_ago=20)
    configs = _worked_with(users_dir, "3_2_9", days_ago=None, debug_mode=False)
    write_yaml(path.join(configs, "secrets.yaml"), {"wingman_pro": "token"})  # A sign-in, just now.
    service = migration_service(boot_config_manager())
    assert service.find_latest_migratable_version(users_dir) == "3_2_10"


def test_untouched_versions_go_by_their_number(users_dir, boot_config_manager):
    for version in ("3_2_9", "3_2_10", "3_1_4"):
        _worked_with(users_dir, version, days_ago=None)
    service = migration_service(boot_config_manager())
    assert service.find_latest_migratable_version(users_dir) == "3_2_10"


def test_an_empty_folder_does_not_hide_unfinished_configs_with_settings(users_dir, boot_config_manager):
    configs = make_old_version(users_dir, "3_1_3", {"Star Citizen": {"Computer.yaml": None}})
    os.remove(path.join(configs, ".migration"))
    makedirs(path.join(users_dir, "3_1_4", "configs"))
    service = migration_service(boot_config_manager())
    assert service.find_latest_migratable_version(users_dir) == "3_1_3"


# ── a crash in the middle ──────────────────────────────────────────────


def test_a_crash_in_a_step_reruns_it_on_the_next_start(users_dir, boot_config_manager, monkeypatch):
    make_old_version(
        users_dir,
        OLD_VERSION_DIR,
        {".Star Citizen": {"Computer.yaml": None}, "_General": {"Clippy.yaml": None}},
    )
    from services.migrations.migration_313_to_314 import Migration313To314

    original = Migration313To314.convert_to_context_state

    def crash(self):
        raise OSError("simulated crash during conversion")

    monkeypatch.setattr(Migration313To314, "convert_to_context_state", crash)
    with pytest.raises(OSError):
        boot_and_migrate(boot_config_manager)

    marker = path.join(users_dir, VERSION_DIR, "configs", ".migration")
    assert not path.exists(marker)

    monkeypatch.setattr(Migration313To314, "convert_to_context_state", original)
    config_manager, _ = boot_and_migrate(boot_config_manager)

    assert path.exists(marker)
    assert config_names(users_dir) == ["General"]
    assert config_manager.find_default_config().name == "General"


def test_a_rerun_over_a_finished_migration_makes_no_duplicates(users_dir, boot_config_manager):
    make_old_version(
        users_dir,
        OLD_VERSION_DIR,
        {"Star Citizen": {"Computer.yaml": None}, "_General": {"Clippy.yaml": None}},
    )
    boot_and_migrate(boot_config_manager)
    os.remove(path.join(users_dir, VERSION_DIR, "configs", ".migration"))

    config_manager, _ = boot_and_migrate(boot_config_manager)

    assert config_names(users_dir) == ["General", "Star Citizen"]
    assert config_manager.find_default_config().name == "General"


# ── a long chain keeps what every step did ─────────────────────────────


def _settings_310() -> dict:
    """A 3.1.0 settings.yaml: the current template without what came later,
    speech-to-text still inside voice_activation, and one user value."""
    settings = read_yaml(path.join(TEMPLATES, "settings.yaml"))
    for key in ("hud_server", "pocket_tts", "llama_cpp", "spoken_language"):
        settings.pop(key, None)
    settings.pop("stt")
    va = settings["voice_activation"]
    va["stt_provider"] = "whispercpp"
    va["languages"] = ["en-US", "de-DE"]
    va["whispercpp"] = {"host": "http://192.168.1.50", "port": 8080, "enable": True}
    va["whispercpp_config"] = {"temperature": 0.0}
    va["fasterwhisper"] = {"model_size": "base", "device": "cpu", "compute_type": "auto", "enable": True}
    va["fasterwhisper_config"] = {"beam_size": 1, "additional_hotwords": []}
    settings["debug_mode"] = True
    return settings


def _defaults_310() -> dict:
    defaults = read_yaml(path.join(TEMPLATES, "defaults.yaml"))
    # Keys later versions dropped, one of them with a user value.
    defaults["features"]["skill_max_input_tokens"] = 12345
    defaults["features"]["remember_messages"] = 99
    defaults["features"]["condense_keep_recent"] = 6
    return defaults


def _make_310(users_dir):
    old_configs = path.join(users_dir, "3_1_0", "configs")
    makedirs(old_configs)
    write_yaml(path.join(old_configs, "settings.yaml"), _settings_310())
    write_yaml(path.join(old_configs, "defaults.yaml"), _defaults_310())
    with open(path.join(old_configs, ".migration"), "w", encoding="UTF-8") as f:
        f.write("Version 3_1_0 - test fixture\n")
    makedirs(path.join(old_configs, "General"))
    shutil.copyfile(
        path.join(TEMPLATES, "General", "Clippy.template.yaml"),
        path.join(old_configs, "General", "Clippy.yaml"),
    )


@pytest.fixture
def migrated_310(users_dir, boot_config_manager):
    _make_310(users_dir)
    return boot_and_migrate(boot_config_manager)


def test_a_long_chain_keeps_the_users_settings(users_dir, migrated_310):
    from api.enums import SttProvider
    from api.interface import SettingsConfig

    config_manager, service = migrated_310
    assert "Unable to migrate settings.yaml" not in service.log_message

    on_disk = read_yaml(path.join(users_dir, VERSION_DIR, "configs", "settings.yaml"))
    settings = SettingsConfig(**on_disk)

    assert settings.debug_mode is True
    # 3.1.0 -> 3.1.1 switched STT to Parakeet, 3.2.1 -> 3.2.2 moved it out of
    # voice_activation: both steps' work arrived.
    assert settings.stt.provider == SttProvider.PARAKEET
    # Fields no step adds came from the current template.
    assert settings.hud_server and settings.pocket_tts and settings.llama_cpp
    # What a step deleted stays deleted; the backfill does not bring it back.
    for key in ("whispercpp", "whispercpp_config", "fasterwhisper", "fasterwhisper_config"):
        assert key not in on_disk["stt"]
    assert "stt_provider" not in on_disk["voice_activation"]
    assert config_manager.settings_config.debug_mode is True

    assert "Unable to migrate defaults.yaml" not in service.log_message
    features = read_yaml(path.join(users_dir, VERSION_DIR, "configs", "defaults.yaml"))["features"]
    for key in ("skill_max_input_tokens", "condense_max_messages", "remember_messages", "condense_keep_recent"):
        assert key not in features


# ── a later step after the 3.1.4 conversion ────────────────────────────


def test_the_conversion_runs_in_its_own_step_folder(users_dir, boot_config_manager, monkeypatch):
    """With a step after 3.1.4, 3_1_4 is an intermediate folder. The legacy
    state still has to be converted there and carried to the end."""
    import services.config_manager as cm_module
    import services.config_migration_service as mig_module
    from services.migrations.base_migration import BaseMigration

    class Migration314ToNext(BaseMigration):
        old_version = "3_1_4"
        new_version = "3_1_9"

    real_discover = mig_module.discover_migrations
    only_up_to_314 = [m for m in real_discover() if m[0] <= "3_1_3"]
    monkeypatch.setattr(
        mig_module,
        "discover_migrations",
        lambda: only_up_to_314 + [("3_1_4", "3_1_9", Migration314ToNext)],
    )

    def writable_dir(subdir: str = ""):
        full_path = path.join(users_dir, "3_1_9", subdir) if subdir else path.join(users_dir, "3_1_9")
        os.makedirs(full_path, exist_ok=True)
        return full_path

    monkeypatch.setattr(cm_module, "get_writable_dir", writable_dir)
    make_old_version(
        users_dir,
        OLD_VERSION_DIR,
        {".Star Citizen": {"Computer.yaml": None}, "_General": {"Clippy.yaml": None}},
    )

    config_manager, _ = boot_and_migrate(boot_config_manager)

    assert config_names(users_dir, "3_1_9") == ["General"]
    with open(path.join(users_dir, "3_1_9", "configs", "context.yaml"), encoding="UTF-8") as f:
        context = yaml.safe_load(f)
    assert context["default_config"] == "General"
    assert "Star Citizen" in context["deleted_template_configs"]
    assert config_manager.find_default_config().name == "General"


def test_the_hud_ends_up_on_from_the_oldest_version(users_dir, boot_config_manager):
    old_version = "2_1_1"
    make_old_version(users_dir, old_version, {"Star Citizen": {"Computer.yaml": None}})
    settings_file = path.join(users_dir, old_version, "configs", "settings.yaml")
    settings = read_yaml(settings_file)
    settings["hud_server"]["enabled"] = False
    write_yaml(settings_file, settings)

    boot_and_migrate(boot_config_manager)

    migrated = read_yaml(path.join(users_dir, VERSION_DIR, "configs", "settings.yaml"))
    assert migrated["hud_server"]["enabled"] is True
