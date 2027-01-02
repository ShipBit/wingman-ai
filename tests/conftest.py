"""Fixtures for tests that boot the config system.

Every place Core writes to (the version's config folder, custom skills, the
audio and lore libraries) is redirected into a pytest tmp folder. The real
templates from the repository are used, the same way main.py boots the app.
"""

import atexit
import os
import shutil
import tempfile
from os import path

import pytest

# Before anything of Core is imported, and not with monkeypatch: whatever a test
# forgets to redirect, or takes back, must not reach the Wingman of whoever runs
# the tests.
_HOME = os.environ.get("WINGMAN_TEST_HOME") or tempfile.mkdtemp(prefix="wingman-tests-")
if "WINGMAN_TEST_HOME" not in os.environ:  # the workers of pytest-xdist share it
    os.environ["WINGMAN_TEST_HOME"] = _HOME
    atexit.register(shutil.rmtree, _HOME, True)
os.environ.pop("WINGMAN_DATA", None)
os.environ.update({name: _HOME for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")})
os.environ.update({name: path.join(_HOME, name) for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME")})

from services.module_manager import set_bundled_skills_dir
from tests.support import REPO_ROOT, VERSION_DIR, migration_modules

set_bundled_skills_dir(path.join(REPO_ROOT, "skills"))


@pytest.fixture(autouse=True)
def _audio_devices_stay_as_they_are(monkeypatch):
    """No test looks at the machine's own audio devices or restarts its
    PortAudio. tests/audio/test_audio_devices_changed.py brings its own."""
    from services.audio import devices

    monkeypatch.setattr(devices.AudioDevices, "outdated", False)
    monkeypatch.setattr(devices.AudioDevices, "refresh", lambda self: False)


@pytest.fixture
def users_dir(tmp_path, monkeypatch):
    """A fake APPDATA/WingmanAI folder. All path helpers point into it."""
    users = tmp_path / "WingmanAI"
    users.mkdir()

    def fake_get_writable_dir(subdir: str = ""):
        base = str(users / VERSION_DIR)
        full_path = path.join(base, subdir) if subdir else base
        os.makedirs(full_path, exist_ok=True)
        return full_path

    def fake_get_users_dir():
        return str(users)

    def subfolder(name):
        def get():
            folder = users / name
            folder.mkdir(exist_ok=True)
            return str(folder)

        return get

    import services.config_manager as cm_module
    import services.config_migration_service as mig_module
    import services.file as file_module

    monkeypatch.setattr(cm_module, "get_writable_dir", fake_get_writable_dir)
    monkeypatch.setattr(cm_module, "get_custom_skills_dir", subfolder("custom_skills"))
    monkeypatch.setattr(mig_module, "get_users_dir", fake_get_users_dir)
    monkeypatch.setattr(mig_module, "get_custom_skills_dir", subfolder("custom_skills"))
    monkeypatch.setattr(mig_module, "get_audio_library_dir", subfolder("audio_library"))
    # Migration steps import the path helpers by name: redirect them in each
    fakes = {
        "get_users_dir": fake_get_users_dir,
        "get_custom_skills_dir": subfolder("custom_skills"),
        "get_audio_library_dir": subfolder("audio_library"),
        "get_writable_dir": fake_get_writable_dir,
    }
    for module in migration_modules():
        for name, fake in fakes.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, fake)
    monkeypatch.setattr(
        file_module, "get_lore_library_dir", subfolder("lore_library"), raising=False
    )

    return str(users)


@pytest.fixture
def boot_config_manager(users_dir):
    """Factory that boots a fresh ConfigManager like main.py does on start."""

    def _boot():
        from services.config_manager import ConfigManager

        return ConfigManager(REPO_ROOT)

    return _boot
