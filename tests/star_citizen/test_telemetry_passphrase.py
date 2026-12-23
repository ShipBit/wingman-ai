"""The game's own passphrase: Wingman finds it, never replaces it, and follows it when it changes. Other tools use the
same one, so a new one cuts them off."""

import asyncio
import os

import pytest

from api.enums import ScTelemetryState
from services.sc_telemetry import game_settings
from services.sc_telemetry import reader as reader_module
from services.sc_telemetry.setup import BACKUP_NAME, Setup, release_passphrase, set_up_in
from tests.star_citizen.gamelog import until


def profile(folder, env="LIVE", passphrase=None, on=True, actions=False, client="0", path="USER/Client", age=0):
    """The player's profile as the game's options menu saves it."""
    file = folder / env / path / client / "Profiles/default/attributes.xml"
    file.parent.mkdir(parents=True, exist_ok=True)
    rows = {"GameTelemetryEnabled": int(on), "GameTelemetryTriggerActions": int(actions)}
    if passphrase is not None:
        rows["GameTelemetryPassphrase"] = passphrase.replace("&", "&amp;")
    file.write_text(
        '<Attributes Version="35">\n <Attr name="MasterVolume" value="1"/>\n'
        + "".join(f' <Attr name="{name}" value="{value}"/>\n' for name, value in rows.items())
        + "</Attributes>\n"
    )
    stamp = file.stat().st_mtime - age
    os.utime(file, (stamp, stamp))
    return file


def config(folder, text, env="LIVE"):
    (folder / env).mkdir(parents=True, exist_ok=True)
    (folder / env / "user.cfg").write_bytes(text)
    return folder / env / "user.cfg"


# --- reading ---------------------------------------------------------------


def test_the_passphrase_the_game_made_is_found_in_the_profile(tmp_path):
    profile(tmp_path, passphrase="fish & ships")
    assert game_settings.passphrases(str(tmp_path)) == ["fish & ships"]
    assert set_up_in(str(tmp_path)) == ["LIVE"]


def test_wine_folder_names_and_the_newest_client_folder(tmp_path):
    profile(tmp_path, passphrase="old", client="0", path="user/client", age=600)
    profile(tmp_path, passphrase="new", client="1", path="user/client")
    assert game_settings.passphrases(str(tmp_path)) == ["new", "old"]


def test_user_cfg_counts_before_the_profile_and_both_are_kept_to_try(tmp_path):
    profile(tmp_path, passphrase="menu", on=False)
    config(tmp_path, b"\xef\xbb\xbfServer.Game.Telemetry.Enabled = 1\r\nserver.game.telemetry.passphrase = file\r\n")
    game = game_settings.read(str(tmp_path), "LIVE")
    assert game.ready and game.passphrases == ("file", "menu")


def test_the_version_played_last_comes_first(tmp_path):
    profile(tmp_path, "LIVE", "live")
    profile(tmp_path, "PTU", "ptu")
    for env, played in (("LIVE", 1000), ("PTU", 2000)):
        (tmp_path / env / "Game.log").touch()
        os.utime(tmp_path / env / "Game.log", (played, played))
    assert game_settings.passphrases(str(tmp_path)) == ["ptu", "live"]


@pytest.mark.parametrize("content", [b"", b"<Attributes", b"\xff\xfe\x00", b"<Attributes><Attr/></Attributes>"])
def test_a_broken_profile_says_nothing(tmp_path, content):
    profile(tmp_path, passphrase="x").write_bytes(content)
    assert game_settings.passphrases(str(tmp_path)) == [] and set_up_in(str(tmp_path)) == []


def test_not_set_up_without_a_passphrase_or_switched_off(tmp_path):
    profile(tmp_path, "LIVE", None)
    profile(tmp_path, "PTU", "ptu", on=False)
    assert set_up_in(str(tmp_path)) == [] and set_up_in("") == []


# --- setting up ------------------------------------------------------------


def test_a_game_in_use_with_other_tools_is_not_touched(tmp_path):
    profile(tmp_path, passphrase="game's own")
    Setup(str(tmp_path), ["LIVE"], False, "wingman's").run()
    assert not (tmp_path / "LIVE/user.cfg").exists()


def test_switched_off_in_the_game_it_is_switched_on_with_the_old_passphrase(tmp_path):
    profile(tmp_path, passphrase="game's own", on=False, actions=True)
    Setup(str(tmp_path), ["LIVE"], False, "wingman's").run()
    # No passphrase in user.cfg: it would stand in the way of "Regenerate" in the game.
    assert (tmp_path / "LIVE/user.cfg").read_bytes() == b"server.game.telemetry.enabled = 1\n"
    assert set_up_in(str(tmp_path)) == ["LIVE"]
    assert game_settings.passphrases(str(tmp_path)) == ["game's own"]


def test_a_passphrase_in_user_cfg_stays_too(tmp_path):
    path = config(tmp_path, b"server.game.telemetry.passphrase = by hand\n")
    Setup(str(tmp_path), ["LIVE"], True, "wingman's").run()
    assert path.read_bytes().startswith(b"server.game.telemetry.passphrase = by hand\n")
    assert b"wingman's" not in path.read_bytes() and set_up_in(str(tmp_path)) == ["LIVE"]


def test_a_new_version_gets_the_passphrase_of_the_one_in_use(tmp_path):
    profile(tmp_path, passphrase="game's own")
    (tmp_path / "PTU").mkdir()
    Setup(str(tmp_path), ["LIVE", "PTU"], False, "wingman's").run()
    assert game_settings.read(str(tmp_path), "PTU").passphrases == ("game's own",)


# --- taking Wingman's own passphrase out of user.cfg again ------------------

WINGMANS = "ab" * 32
LINES = f"r_displayInfo = 1\r\nserver.game.telemetry.enabled = 1\r\nserver.game.telemetry.passphrase = {WINGMANS}\r\n".encode()


def test_wingmans_passphrase_leaves_user_cfg_once_the_game_has_saved_it(tmp_path):
    path = config(tmp_path, LINES)
    assert release_passphrase(str(tmp_path)) == []  # the game has not saved one yet
    profile(tmp_path, passphrase=WINGMANS)
    assert release_passphrase(str(tmp_path)) == ["LIVE"]
    assert path.read_bytes() == b"r_displayInfo = 1\r\nserver.game.telemetry.enabled = 1\r\n"
    assert set_up_in(str(tmp_path)) == ["LIVE"] and game_settings.passphrases(str(tmp_path)) == [WINGMANS]
    assert release_passphrase(str(tmp_path)) == []


def test_after_regenerate_the_new_one_wins_but_not_an_older_profile(tmp_path):
    path = config(tmp_path, LINES)
    # Wingman wrote user.cfg after the game last ran: the game takes it at its next start.
    profile(tmp_path, passphrase="before", age=600)
    assert release_passphrase(str(tmp_path)) == [] and WINGMANS.encode() in path.read_bytes()
    profile(tmp_path, passphrase="regenerated", age=-5)
    assert release_passphrase(str(tmp_path)) == ["LIVE"]
    assert game_settings.passphrases(str(tmp_path)) == ["regenerated"]


def test_a_line_of_the_players_own_stays(tmp_path):
    path = config(tmp_path, b"r_displayInfo = 1\nserver.game.telemetry.passphrase = my own words\n")
    profile(tmp_path, passphrase="my own words")
    assert release_passphrase(str(tmp_path)) == []
    # Set up by Wingman with a passphrase the player had typed in there: that line is Wingman's.
    path.with_name(BACKUP_NAME).write_bytes(b"r_displayInfo = 1\n")
    assert release_passphrase(str(tmp_path)) == ["LIVE"]
    assert path.read_bytes() == b"r_displayInfo = 1\n"


def test_a_line_the_game_does_not_take_stays_and_does_not_get_in_the_way(tmp_path):
    line = "server.game.telemetry.passphrase = Schlüssel\n".encode()
    path = config(tmp_path, line)
    profile(tmp_path, passphrase="game's own")
    assert release_passphrase(str(tmp_path)) == [] and path.read_bytes() == line


def test_nothing_is_written_through_a_link(tmp_path):
    (tmp_path / "shared.cfg").write_bytes(LINES)
    profile(tmp_path, passphrase=WINGMANS)
    (tmp_path / "LIVE/user.cfg").symlink_to(tmp_path / "shared.cfg")
    assert release_passphrase(str(tmp_path)) == [] and (tmp_path / "shared.cfg").read_bytes() == LINES


# --- connecting ------------------------------------------------------------


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(reader_module, "LOOK_AGAIN_S", 0.1)


def connect(telemetry, folder, stored, steps):
    """Runs the telemetry with the passphrase Wingman has; returns what it was told to keep and the states."""
    kept, states = [], []

    async def keep(passphrase):
        kept.append(passphrase)

    async def changed(status):
        states.append(status.state)

    async def run():
        telemetry.passphrase_callback, telemetry.status_callback = keep, changed
        await telemetry.apply_settings(True, str(folder), passphrase=stored)
        try:
            await steps()
        finally:
            await telemetry.stop()

    asyncio.run(run())
    return kept, states


def test_connects_with_the_games_passphrase_and_keeps_it(telemetry, game, quick, tmp_path):
    game.passphrase = "game's own"
    profile(tmp_path, passphrase="game's own")

    async def steps():
        await until(lambda: telemetry.status().state == ScTelemetryState.CONNECTED)
        await until(lambda: telemetry._connection[1] == "game's own")

    for stored in ("", "wingman's old one"):
        kept, states = connect(telemetry, tmp_path, stored, steps)
        assert kept == ["game's own"]
        assert ScTelemetryState.PASSPHRASE_WRONG not in states  # one refused try is no news for the player


def test_the_right_passphrase_is_not_reported_as_new(telemetry, game, quick, tmp_path):
    game.passphrase = "same"
    profile(tmp_path, passphrase="same")

    async def steps():
        await until(lambda: telemetry.status().state == ScTelemetryState.CONNECTED)

    assert connect(telemetry, tmp_path, "same", steps)[0] == []


def test_a_new_passphrase_in_the_game_is_followed(telemetry, game, quick, tmp_path):
    game.passphrase = "first"
    profile(tmp_path, passphrase="first", age=60)

    async def steps():
        await until(lambda: telemetry.status().state == ScTelemetryState.CONNECTED)
        game.passphrase = "second"
        game.close_stream()
        await until(lambda: telemetry.status().state == ScTelemetryState.PASSPHRASE_WRONG)
        game.open_stream()
        profile(tmp_path, passphrase="second")  # the game saves it later
        await until(lambda: telemetry.status().state == ScTelemetryState.CONNECTED)

    assert connect(telemetry, tmp_path, "first", steps)[0] == ["second"]


def test_telemetry_switched_on_in_the_game_later_is_noticed(telemetry, game, quick, tmp_path):
    game.passphrase = "made just now"

    async def steps():
        await until(lambda: telemetry.status().state == ScTelemetryState.PASSPHRASE_MISSING)
        profile(tmp_path, passphrase="made just now")
        await until(lambda: telemetry.status().state == ScTelemetryState.CONNECTED)

    assert connect(telemetry, tmp_path, "", steps)[0] == ["made just now"]


def test_when_the_game_answers_the_passphrase_leaves_user_cfg(telemetry, game, quick, tmp_path):
    game.passphrase = WINGMANS
    path = config(tmp_path, LINES)
    profile(tmp_path, passphrase=WINGMANS)

    async def steps():
        await until(lambda: telemetry.status().state == ScTelemetryState.CONNECTED)
        await until(lambda: b"passphrase" not in path.read_bytes())
        assert telemetry.status().set_up_in == ["LIVE"]

    connect(telemetry, tmp_path, WINGMANS, steps)
