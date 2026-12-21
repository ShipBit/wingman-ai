"""Setting up Game Telemetry in the game's user.cfg: when Wingman writes, when it does not, and that a failure
leaves no game version half set up."""

import pytest

from services.sc_telemetry.setup import BACKUP_NAME, Setup, set_up_in
from services.star_citizen.game_folder import inspect_game_folder


def test_no_game_folder_is_refused_before_anything_is_written(tmp_path):
    for folder in ("", str(tmp_path / "missing")):
        with pytest.raises(ValueError):
            Setup(folder, ["LIVE"], False)
    assert list(tmp_path.iterdir()) == []


def test_a_folder_without_game_versions_has_nothing_to_set_up(tmp_path):
    (tmp_path / "Screenshots").mkdir()
    folder = inspect_game_folder(str(tmp_path))
    assert folder.exists and folder.environments == []
    with pytest.raises(ValueError):
        Setup(str(tmp_path), folder.environments, False)


def test_a_failed_write_restores_every_file_already_written(tmp_path):
    (tmp_path / "LIVE").mkdir()
    live = tmp_path / "LIVE/user.cfg"
    live.write_bytes(b"r_displayInfo = 1\n")
    # A user.cfg that cannot be read or replaced: here a folder of that name.
    (tmp_path / "PTU/user.cfg").mkdir(parents=True)

    setup = Setup(str(tmp_path), ["LIVE", "PTU"], False)
    with pytest.raises(OSError):
        setup.run()

    assert live.read_bytes() == b"r_displayInfo = 1\n"
    assert set_up_in(str(tmp_path), setup.secret) == []


def test_a_new_file_is_removed_again_when_a_later_one_fails(tmp_path):
    (tmp_path / "LIVE").mkdir()
    (tmp_path / "PTU/user.cfg").mkdir(parents=True)
    with pytest.raises(OSError):
        Setup(str(tmp_path), ["LIVE", "PTU"], True).run()
    assert not (tmp_path / "LIVE/user.cfg").exists()


def test_a_game_set_up_already_is_not_written_again(tmp_path):
    (tmp_path / "LIVE").mkdir()
    path = tmp_path / "LIVE/user.cfg"
    path.write_bytes(b"before wingman\n")
    first = Setup(str(tmp_path), ["LIVE"], True)
    first.run()
    written = path.stat().st_mtime_ns
    path.with_name(BACKUP_NAME).unlink()

    again = Setup(str(tmp_path), ["LIVE"], True, first.secret)
    again.run()

    assert again.saved == {}
    assert path.stat().st_mtime_ns == written
    # Nothing written, so no backup of Wingman's own file either.
    assert not path.with_name(BACKUP_NAME).exists()
    assert set_up_in(str(tmp_path), first.secret) == ["LIVE"]


def test_a_new_game_version_is_set_up_beside_one_that_is_set_up(tmp_path):
    (tmp_path / "LIVE").mkdir()
    first = Setup(str(tmp_path), ["LIVE"], False)
    first.run()
    (tmp_path / "PTU").mkdir()

    again = Setup(str(tmp_path), ["LIVE", "PTU"], False, first.secret)
    again.run()

    assert list(again.saved) == [tmp_path / "PTU/user.cfg"]
    assert set_up_in(str(tmp_path), first.secret) == ["LIVE", "PTU"]


def test_switching_the_actions_rewrites_a_game_set_up_already(tmp_path):
    (tmp_path / "LIVE").mkdir()
    first = Setup(str(tmp_path), ["LIVE"], False)
    first.run()
    Setup(str(tmp_path), ["LIVE"], True, first.secret).run()
    assert b"trigger.actions.enabled = 1" in (tmp_path / "LIVE/user.cfg").read_bytes()
