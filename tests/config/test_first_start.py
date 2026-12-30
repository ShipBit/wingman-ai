"""The first start of a version: Core creates its folders, copies the templates
and migrates the older version's configs. A second Core may start at the same
moment (WINGMAN-CORE-88, WINGMAN-CORE-5B), and Core may be ended halfway."""

import os
import shutil
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from os import path
from pathlib import Path
from types import SimpleNamespace

import pytest

import services.file as file_module
from tests.support import (
    REPO_ROOT,
    TEMPLATES,
    VERSION_DIR,
    make_old_version,
    migration_service,
    read_yaml,
    write_yaml,
)


class Killed(BaseException):
    """The process ends here: nothing in Core may catch it."""


@pytest.fixture
def app_data(tmp_path, monkeypatch):
    """WingmanAI's folder, reached through the real path helpers."""

    def use(name: str) -> Path:
        base = tmp_path / name / "WingmanAI"
        monkeypatch.setattr(
            file_module,
            "PlatformDirs",
            lambda version=None, **_: SimpleNamespace(
                user_data_dir=str(base / version if version else base)
            ),
        )
        return base

    return use


def boot():
    from services.config_manager import ConfigManager

    config_manager = ConfigManager(REPO_ROOT)
    migration_service(config_manager).migrate_to_latest()
    return config_manager


def version_before(steps: int) -> str:
    """The version an update to this Core has so many migration steps from."""
    from services.migrations import discover_migrations

    chain = [old for old, _, _ in discover_migrations()]
    current = chain.index(VERSION_DIR) if VERSION_DIR in chain else len(chain)
    return chain[current - steps]


def files_in(folder: Path) -> dict[str, bytes]:
    return {
        str(file.relative_to(folder)): file.read_bytes()
        for file in sorted(folder.rglob("*"))
        # The log of the migration carries the time.
        if file.is_file() and file.name != ".migration"
    }


def die_in_copy(monkeypatch, number: int) -> None:
    """End the process in the middle of the given file copy: half of the file
    is written."""
    real = shutil.copyfile
    copies = 0

    def copyfile(source, target, **kwargs):
        nonlocal copies
        copies += 1
        if copies == number:
            data = Path(source).read_bytes()
            Path(target).write_bytes(data[: len(data) // 2])
            raise Killed()
        return real(source, target, **kwargs)

    monkeypatch.setattr(shutil, "copyfile", copyfile)


def die_in_write(monkeypatch, number: int) -> None:
    """The same for the given config file Core writes itself."""
    import services.config_manager as cm_module

    real = cm_module.ConfigManager.write_config
    writes = 0

    def write_config(self, file_path, content):
        nonlocal writes
        writes += 1
        if writes != number:
            return real(self, file_path, content)

        def cut_off(source, target):
            data = Path(source).read_bytes()
            Path(source).write_bytes(data[: len(data) // 2])
            raise Killed()

        with monkeypatch.context() as patch:
            patch.setattr(cm_module, "move_into_place", cut_off)
            return real(self, file_path, content)

    monkeypatch.setattr(cm_module.ConfigManager, "write_config", write_config)


def template_file_count() -> int:
    skipped = {"skills", "pocket_tts", "pronunciation"}
    root = Path(REPO_ROOT, "templates")
    return sum(
        1
        for file in root.rglob("*")
        if file.is_file()
        and file.name != ".DS_Store"
        and not skipped & set(file.relative_to(root).parts)
    )


def test_a_first_start_ended_halfway_is_completed_by_the_next(app_data, monkeypatch):
    complete = app_data("complete")
    boot()
    expected = files_in(complete / VERSION_DIR)

    for number in range(1, template_file_count() + 1):
        halfway = app_data(f"halfway-{number}")
        with monkeypatch.context() as patch:
            die_in_copy(patch, number)
            with pytest.raises(Killed):
                boot()

        boot()

        got = files_in(halfway / VERSION_DIR)
        assert got == expected, f"copy {number}"


@pytest.mark.parametrize("steps", [1, 2])
@pytest.mark.parametrize("die", [die_in_copy, die_in_write])
def test_an_update_ended_halfway_keeps_what_the_user_made(app_data, monkeypatch, die, steps):
    """Ended at every place, twice in a row. With two steps the second start may go on from the version between."""
    old_version = version_before(steps)

    def old_install(name: str) -> Path:
        base = app_data(name)
        configs = make_old_version(
            str(base),
            old_version,
            {
                "General": {"Clippy.yaml": None},
                "Mine": {"Buddy.yaml": {"name": "Buddy", "prompts": {"backstory": "my own"}}},
            },
        )
        settings = read_yaml(path.join(configs, "settings.yaml"))
        settings["debug_mode"] = True
        write_yaml(path.join(configs, "settings.yaml"), settings)
        return base

    def killed_at(number: int) -> bool:
        with monkeypatch.context() as patch:
            die(patch, number)
            try:
                boot()
            except Killed:
                return True
        return False

    complete = old_install("complete")
    boot()
    expected = files_in(complete / VERSION_DIR)
    assert read_yaml(complete / VERSION_DIR / "configs" / "settings.yaml")["debug_mode"] is True
    assert "my own" in (complete / VERSION_DIR / "configs" / "Mine" / "Buddy.yaml").read_text()

    # Through the whole start: the templates, then the migration.
    number = 1
    while True:
        halfway = old_install(f"halfway-{number}")
        before = files_in(halfway / old_version)
        if not killed_at(number):
            break
        killed_at(number)

        boot()

        got = files_in(halfway / VERSION_DIR)
        assert got == expected, f"interruption {number}"
        assert files_in(halfway / old_version) == before
        number += 1
    assert number > 5


OWN = {"name": "Mine", "record_bindings": [], "prompts": {"backstory": "my own"}}
CLIPPY = {"General": {"Clippy.yaml": None}}


@pytest.mark.parametrize(
    ("configs", "context", "wingmen"),
    [
        pytest.param(CLIPPY, {}, {"Star Citizen/ATC", "Star Citizen/Computer"}, id="never had it"),
        pytest.param(
            {**CLIPPY, "Star Citizen": {"Computer.yaml": OWN, "ATC.yaml": None, "Extra.yaml": OWN}},
            {},
            {"Star Citizen/ATC", "Star Citizen/Computer", "Star Citizen/Extra"},
            id="changed it",
        ),
        pytest.param(CLIPPY, {"deleted_template_configs": ["Star Citizen"]}, set(), id="deleted it"),
        pytest.param(
            {**CLIPPY, "My Game": {"Computer.yaml": OWN}},
            {"default_config": "My Game", "deleted_template_configs": ["Star Citizen"]},
            {"My Game/Computer"},
            id="renamed it",
        ),
        pytest.param(
            {**CLIPPY, "Star Citizen": {"Computer.yaml": OWN}},
            {"deleted_template_wingmen": {"Star Citizen": ["ATC"]}},
            {"Star Citizen/Computer"},
            id="deleted a wingman",
        ),
        pytest.param(
            {**CLIPPY, "Star Citizen": {}},
            {"deleted_template_wingmen": {"Star Citizen": ["ATC", "Computer"]}},
            set(),
            id="deleted every wingman",
        ),
    ],
)
@pytest.mark.parametrize("ended", [None, "in the first step", "between the steps"])
def test_an_update_over_two_versions_ends_with_the_users_wingmen(
    app_data, monkeypatch, configs, context, wingmen, ended
):
    """Deleted and renamed configs came back with every update, and the shipped ones were missing after one that
    was ended between two steps."""
    from services.config_migration_service import ConfigMigrationService as Service

    old_version = version_before(2)
    base = app_data("update")
    old_configs = make_old_version(str(base), old_version, configs)
    write_yaml(path.join(old_configs, "context.yaml"), {"default_config": "General", **context})
    before = files_in(base / old_version)

    if ended:
        real = Service.migrate

        def migrate(self, old, new, **steps):
            if ended == "between the steps" and old == old_version:
                return real(self, old, new, **steps)
            raise Killed()

        with monkeypatch.context() as patch:
            patch.setattr(Service, "migrate", lambda self, old_version, new_version, **steps: migrate(
                self, old_version, new_version, **steps))
            with pytest.raises(Killed):
                boot()

    for start in ("the update", "the start after it"):
        boot()
        new_configs = base / VERSION_DIR / "configs"
        found = {str(f.relative_to(new_configs).with_suffix("")) for f in new_configs.glob("*/*.yaml")}
        assert found == {"General/Clippy"} | wingmen, start
        for name in wingmen:
            if name.endswith(("Extra", "My Game/Computer")) or (name.endswith("Computer") and "Star Citizen" in configs):
                assert "my own" in (new_configs / f"{name}.yaml").read_text(), name
    assert files_in(base / old_version) == before


def test_a_version_an_older_core_left_between_two_steps_is_completed(app_data):
    """Older Cores put the templates into the version between, which the next step took for the user's config."""
    base = app_data("left")
    between = make_old_version(str(base), version_before(1), CLIPPY)
    shutil.copytree(path.join(TEMPLATES, "Star Citizen"), path.join(between, "Star Citizen"))

    boot()

    star_citizen = base / VERSION_DIR / "configs" / "Star Citizen"
    assert (star_citizen / "Computer.yaml").is_file() and (star_citizen / "ATC.yaml").is_file()


@pytest.mark.parametrize("left", ["cut off", "empty"])
def test_defaults_an_older_core_left_unfinished_do_not_stop_the_start(app_data, left):
    """Core died on them before the migration could write them again, and so
    did every following start."""
    base = app_data("defaults")
    make_old_version(str(base), "3_3_3", {"General": {"Clippy.yaml": None}})
    defaults = base / VERSION_DIR / "configs" / "defaults.yaml"
    defaults.parent.mkdir(parents=True)
    # Ends inside a key, so it is no YAML at all.
    defaults.write_text("prompts:\n  system_prompt: hello\nfeat" if left == "cut off" else "")

    config_manager = boot()

    assert config_manager.load_defaults_config() is not None
    assert read_yaml(defaults).keys() >= read_yaml(path.join(TEMPLATES, "defaults.yaml")).keys()


def test_two_threads_may_save_the_same_config(app_data):
    base = app_data("threads")
    config_manager = boot()
    target = base / VERSION_DIR / "configs" / "context.yaml"

    with ThreadPoolExecutor(8) as threads:
        list(
            threads.map(
                lambda number: config_manager.write_config(str(target), {"value": [number] * 500}),
                range(200),
            )
        )

    assert len(set(read_yaml(target)["value"])) == 1


def test_a_config_that_is_a_link_stays_one(app_data, tmp_path):
    base = app_data("linked")
    config_manager = boot()
    settings = base / VERSION_DIR / "configs" / "settings.yaml"
    elsewhere = tmp_path / "synced.yaml"
    settings.rename(elsewhere)
    settings.symlink_to(elsewhere)

    config_manager.settings_config.debug_mode = True
    config_manager.save_settings_config()

    assert settings.is_symlink()
    assert read_yaml(elsewhere)["debug_mode"] is True


def test_an_empty_wingman_left_by_an_older_core_is_filled_again(app_data):
    """Before, a start ended in the middle of a copy left an empty file, and
    every later start took it for the user's."""
    base = app_data("empty")
    boot()
    clippy = base / VERSION_DIR / "configs" / "General" / "Clippy.yaml"
    complete = clippy.read_bytes()
    clippy.write_bytes(b"")

    boot()

    assert clippy.read_bytes() == complete


def test_a_file_that_appears_during_the_copy_is_not_overwritten(app_data, monkeypatch):
    base = app_data("appears")
    clippy = base / VERSION_DIR / "configs" / "General" / "Clippy.yaml"
    mine = Path(TEMPLATES, "General", "Clippy.template.yaml").read_text(encoding="UTF-8") + "\n# mine\n"
    real = shutil.copyfile

    def copyfile(source, target, **kwargs):
        if path.basename(source) == "Clippy.template.yaml":
            clippy.write_text(mine, encoding="UTF-8")
        return real(source, target, **kwargs)

    monkeypatch.setattr(shutil, "copyfile", copyfile)

    boot()

    assert clippy.read_text(encoding="UTF-8") == mine
    assert sorted(os.listdir(clippy.parent)) == sorted(
        name.replace(".template", "") for name in os.listdir(path.join(TEMPLATES, "General"))
        if name != ".DS_Store"
    )


def test_a_core_that_waited_finds_everything_in_place(tmp_path):
    """Two real processes started together. Copying is slowed down, so without
    the lock both are in the middle of it at the same time. The first ends as
    soon as it is through, like one that is replaced by a restart."""
    script = tmp_path / "core.py"
    script.write_text(
        textwrap.dedent(
            """
            import shutil, sys, time
            sys.path.insert(0, sys.argv[1])
            from services.config_manager import ConfigManager
            from services.config_migration_service import ConfigMigrationService
            from services.core_lock import claim_data_folder
            from services.system_manager import SystemManager

            copies = 0
            real = shutil.copyfile
            def slow(*args, **kwargs):
                global copies
                copies += 1
                time.sleep(0.05)
                return real(*args, **kwargs)
            shutil.copyfile = slow

            # Core sends stdout to its log, too.
            print("up", file=sys.__stdout__, flush=True)
            sys.stdin.readline()
            lock = claim_data_folder(port=1)
            config_manager = ConfigManager(sys.argv[1])
            ConfigMigrationService(config_manager, SystemManager()).migrate_to_latest()
            print("copies", copies, file=sys.__stdout__, flush=True)
            """
        ),
        encoding="UTF-8",
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("XDG_")}
    env["HOME"] = str(tmp_path)
    cores = [
        subprocess.Popen(
            [sys.executable, str(script), REPO_ROOT],
            env=env,
            cwd=tmp_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for _ in range(2)
    ]
    try:
        for core in cores:
            while "up" not in core.stdout.readline():
                assert core.poll() is None
        for core in cores:
            core.stdin.write("go\n")
            core.stdin.flush()
        outputs = [core.communicate(timeout=60)[0] for core in cores]
    finally:
        for core in cores:
            core.kill()

    assert [core.returncode for core in cores] == [0, 0], outputs
    copies = sorted(int(output.split("copies ")[1].split()[0]) for output in outputs)
    assert copies == [0, template_file_count()], outputs
