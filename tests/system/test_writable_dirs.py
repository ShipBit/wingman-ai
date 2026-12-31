"""Folders Core creates while somebody else creates them too: another thread,
or a second Core started at the same moment."""

import os
import tempfile
from types import SimpleNamespace

import pytest

import services.file as file_module


@pytest.fixture
def app_data(tmp_path, monkeypatch):
    monkeypatch.setattr(
        file_module,
        "PlatformDirs",
        lambda **kwargs: SimpleNamespace(user_data_dir=str(tmp_path / "WingmanAI")),
    )
    return tmp_path / "WingmanAI"


def test_a_folder_created_meanwhile_is_no_error(app_data, monkeypatch):
    real_mkdir = os.mkdir

    def somebody_else_was_faster(folder, *args, **kwargs):
        real_mkdir(folder, *args, **kwargs)
        raise FileExistsError(17, "File exists", folder)

    monkeypatch.setattr(os, "mkdir", somebody_else_was_faster)

    assert file_module.get_writable_dir("logs") == str(app_data / "logs")
    assert file_module.get_custom_skills_dir() == str(app_data / "custom_skills")


def test_a_new_folder_that_is_not_readable_yet_is_waited_for(app_data, monkeypatch):
    """What Windows did in WINGMAN-CORE-88: mkdir says the folder exists, and
    for a moment isdir says it does not."""
    edge = app_data / "edge"
    edge.mkdir(parents=True)
    answers = {"exists": 1, "isdir": 2}

    def late(name):
        real = getattr(os.path, name)

        def ask(target):
            if os.fspath(target) == str(edge) and answers[name] > 0:
                answers[name] -= 1
                return False
            return real(target)

        return ask

    for name in answers:
        monkeypatch.setattr(os.path, name, late(name))

    assert file_module.get_writable_dir("edge") == str(edge)
    assert answers["isdir"] == 0


@pytest.mark.parametrize("subdir", ["edge", os.path.join("edge", "voices")])
def test_a_file_in_the_place_of_a_folder_is_named_and_kept(app_data, subdir):
    app_data.mkdir()
    (app_data / "edge").write_text("mine")

    with pytest.raises(NotADirectoryError) as error:
        file_module.get_writable_dir(subdir)

    assert str(app_data / "edge") in str(error.value)
    assert "file" in str(error.value)
    assert (app_data / "edge").read_text() == "mine"


def test_a_link_to_nowhere_is_named(app_data):
    """A models folder moved to a drive that is not connected."""
    app_data.mkdir()
    (app_data / "models").symlink_to(app_data / "unplugged", target_is_directory=True)

    with pytest.raises(NotADirectoryError) as error:
        file_module.get_models_dir()

    assert str(app_data / "models") in str(error.value)
    assert "link" in str(error.value)


def test_a_scanner_on_the_new_file_delays_the_move(tmp_path, monkeypatch):
    """Windows refuses to rename a file that is being read."""
    real, refusals = os.replace, [2]

    def replace(source, target):
        if refusals[0]:
            refusals[0] -= 1
            raise PermissionError(13, "in use", source)
        real(source, target)

    monkeypatch.setattr(file_module, "replace", replace)
    (tmp_path / "a.part").write_text("whole")

    file_module.move_into_place(str(tmp_path / "a.part"), str(tmp_path / "a"))

    assert os.listdir(tmp_path) == ["a"]
    assert (tmp_path / "a").read_text() == "whole"


def test_a_file_that_stays_in_use_is_copied(tmp_path, monkeypatch):
    def replace(source, target):
        raise PermissionError(13, "in use", source)

    monkeypatch.setattr(file_module, "replace", replace)
    monkeypatch.setattr(file_module, "WAIT_SECONDS", 0.1)
    (tmp_path / "a.part").write_text("whole")

    file_module.move_into_place(str(tmp_path / "a.part"), str(tmp_path / "a"))

    assert (tmp_path / "a").read_text() == "whole"


def test_no_test_reaches_the_users_own_folder():
    """Without any fixture that redirects it."""
    folder = os.path.realpath(file_module.get_users_dir())
    assert folder.startswith(os.path.realpath(tempfile.gettempdir()))
