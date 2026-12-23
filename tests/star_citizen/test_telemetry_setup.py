"""Setting up Game Telemetry in the game's user.cfg: when Wingman writes, when it does not, and that a failure
leaves no game version half set up."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import wingman_core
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
    assert set_up_in(str(tmp_path)) == []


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
    assert set_up_in(str(tmp_path)) == ["LIVE"]


def test_a_new_game_version_is_set_up_beside_one_that_is_set_up(tmp_path):
    (tmp_path / "LIVE").mkdir()
    first = Setup(str(tmp_path), ["LIVE"], False)
    first.run()
    (tmp_path / "PTU").mkdir()

    again = Setup(str(tmp_path), ["LIVE", "PTU"], False, first.secret)
    again.run()

    assert list(again.saved) == [tmp_path / "PTU/user.cfg"]
    assert set_up_in(str(tmp_path)) == ["LIVE", "PTU"]


def test_actions_are_switched_on_in_a_game_set_up_already_and_never_off(tmp_path):
    (tmp_path / "LIVE").mkdir()
    first = Setup(str(tmp_path), ["LIVE"], False)
    first.run()
    Setup(str(tmp_path), ["LIVE"], True, first.secret).run()
    assert b"trigger.actions.enabled = 1" in (tmp_path / "LIVE/user.cfg").read_bytes()
    # Off in Wingman does not take them from the player's other tools.
    Setup(str(tmp_path), ["LIVE"], False, first.secret).run()
    assert b"trigger.actions.enabled = 1" in (tmp_path / "LIVE/user.cfg").read_bytes()


def set_up_all(tmp_path, monkeypatch):
    """The setup as the client asks for it, for every version in the game folder `tmp_path/StarCitizen`. Returns
    what it answered (the versions, or the refusal) and what it told the player."""
    monkeypatch.setattr(wingman_core, "telemetry_on", lambda settings: True)
    said = []

    async def save():
        return True

    async def print_async(text, **_):
        said.append(text)

    core = SimpleNamespace(
        settings_service=SimpleNamespace(settings=SimpleNamespace(
            star_citizen=SimpleNamespace(game_path=str(tmp_path / "StarCitizen")),
            sc_telemetry=SimpleNamespace(actions=False),
        )),
        secret_keeper=SimpleNamespace(secrets={}, save=save),
        printr=SimpleNamespace(print=lambda *a, **k: None, print_async=print_async),
        _sc_setup_lock=asyncio.Lock(),
    )
    try:
        answer = asyncio.run(wingman_core.WingmanCore.setup_sc_telemetry(core, None, None))
    except HTTPException as error:
        answer = error
    return answer, " ".join(said)


@pytest.fixture
def game(tmp_path):
    """A game folder with LIVE in it, and a folder and a user.cfg outside of it to link to."""
    (tmp_path / "StarCitizen/LIVE").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere/user.cfg").write_bytes(b"shared = 1\n")
    return tmp_path / "StarCitizen"


@pytest.mark.parametrize("what", ["folder", "user.cfg"])
def test_a_linked_version_is_left_out_and_the_others_are_set_up(game, tmp_path, monkeypatch, what):
    outside = tmp_path / "elsewhere"
    if what == "folder":
        (game / "PTU").symlink_to(outside, target_is_directory=True)
    else:
        (game / "PTU").mkdir()
        (game / "PTU/user.cfg").symlink_to(outside / "user.cfg")

    answer, said = set_up_all(tmp_path, monkeypatch)

    assert answer == ["LIVE"]
    assert b"telemetry.enabled = 1" in (game / "LIVE/user.cfg").read_bytes()
    assert (outside / "user.cfg").read_bytes() == b"shared = 1\n"
    assert [p.name for p in outside.iterdir()] == ["user.cfg"]
    assert "PTU is a link" in said


def test_a_version_linked_to_one_that_is_set_up_counts_as_set_up(game, tmp_path, monkeypatch):
    (game / "PTU").symlink_to(game / "LIVE", target_is_directory=True)
    answer, said = set_up_all(tmp_path, monkeypatch)
    assert answer == ["LIVE", "PTU"]
    assert "link" not in said


def test_only_linked_versions_are_refused_with_the_real_reason(game, tmp_path, monkeypatch):
    (game / "LIVE/user.cfg").symlink_to(tmp_path / "elsewhere/user.cfg")
    answer, said = set_up_all(tmp_path, monkeypatch)
    assert answer.status_code == 400 and "user.cfg in LIVE is a link" in answer.detail
    assert "user.cfg in LIVE is a link" in said and "check the game folder" not in said
    assert (tmp_path / "elsewhere/user.cfg").read_bytes() == b"shared = 1\n"
