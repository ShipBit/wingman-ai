"""Only Wingman itself works in the user's folder. A script or a `python -c` that
imports Core used to write its log there, next to the configs and secrets."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import services.file as file_module
from services.file import get_models_dir, get_users_dir, get_writable_dir
from tests.support import REPO_ROOT, VERSION_DIR

LOGS = "from services.printr import Printr; Printr().print('hello', server_only=True)"


def run(code: str, home: Path, **more: str) -> str:
    """What a Python of its own, with an empty user folder, says on the console."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("XDG_")}
    env |= {"HOME": str(home), **more}
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stderr


def logs_in(folder: Path) -> list[str]:
    return [log.read_text(encoding="utf-8") for log in folder.rglob("wingman-core.*.log")]


def test_a_script_leaves_the_users_folder_alone(tmp_path):
    console = run(LOGS, tmp_path)

    folder = re.search(r"Data folder: (.+?) \(temporary", console)
    assert folder, console
    assert "WINGMAN_DATA" in console
    assert list(tmp_path.iterdir()) == []
    if sys.platform != "win32":  # Windows keeps a file that is open
        assert not os.path.exists(folder[1])


def test_a_script_writes_where_it_is_told_to(tmp_path):
    home, data = tmp_path / "home", tmp_path / "data"
    home.mkdir()

    run(LOGS, home, WINGMAN_DATA=str(data))

    [log] = logs_in(data / VERSION_DIR)
    assert "Data folder: " in log.splitlines()[0] and "(from WINGMAN_DATA)" in log.splitlines()[0]
    assert list(home.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="the user's folder of Windows cannot be moved with HOME")
def test_a_build_works_in_the_users_folder(tmp_path):
    """main.py from source is in test_core_lock.py: it meets the Core in that folder."""
    run(f"import sys; sys.frozen = True; {LOGS}", tmp_path)

    [log] = logs_in(tmp_path)
    assert "temporary" not in log


def test_the_named_folder_wins_for_wingman_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(file_module, "started_by_main", True)
    monkeypatch.setenv("WINGMAN_DATA", str(tmp_path))

    assert get_users_dir() == str(tmp_path)
    assert get_writable_dir("logs") == str(tmp_path / VERSION_DIR / "logs")
    assert get_models_dir() == str(tmp_path / "models")
