"""Core keeps the player's cockpits for every screen: the app, a tablet, an OBS source."""

import pytest

from services import cockpit_library
from services.cockpit_library import CockpitLibrary, Conflict, TooLarge
from services.lan_address import rank


def test_the_library_is_there_again_after_a_restart(tmp_path):
    library = CockpitLibrary(str(tmp_path))
    assert library.get() == (0, None)
    assert library.put({"library": [{"id": "a", "name": "Jäger"}]}, 0) == 1
    assert CockpitLibrary(str(tmp_path)).get() == (1, {"library": [{"id": "a", "name": "Jäger"}]})


def test_a_screen_that_is_behind_cannot_overwrite_a_newer_change(tmp_path):
    library = CockpitLibrary(str(tmp_path))
    library.put({"from": "desktop"}, 0)
    with pytest.raises(Conflict):
        library.put({"from": "tablet"}, 0)
    assert library.get() == (1, {"from": "desktop"})


def test_an_unreadable_library_is_set_aside(tmp_path):
    (tmp_path / "library.json").write_text("{ half a file")
    library = CockpitLibrary(str(tmp_path))
    assert library.get() == (0, None)
    library.put({"new": True}, 0)
    kept = [f for f in tmp_path.iterdir() if ".broken-" in f.name]
    assert [f.read_text() for f in kept] == ["{ half a file"]


def test_a_library_beyond_the_limit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(cockpit_library, "MAX_BYTES", 40)
    library = CockpitLibrary(str(tmp_path))
    with pytest.raises(TooLarge):
        library.put({"x": "y" * 100}, 0)
    assert library.get() == (0, None)


def test_the_home_network_comes_before_vpns_and_virtual_machines():
    assert rank(["10.8.0.2", "172.20.0.1", "192.168.1.20", "127.0.0.1", "169.254.3.4", "100.90.1.1", "192.168.1.20"]) == [
        "192.168.1.20",
        "10.8.0.2",
        "172.20.0.1",
    ]


def test_a_home_network_outside_the_private_ranges_is_found():
    assert rank(["11.0.0.5"], route="11.0.0.5") == ["11.0.0.5"]
    # Before a virtual machine's network, after the usual home ranges.
    assert rank(["172.20.0.1", "11.0.0.5"], route="11.0.0.5") == ["11.0.0.5", "172.20.0.1"]
    assert rank(["192.168.1.20"], route="100.90.1.1") == ["192.168.1.20", "100.90.1.1"]


def test_a_computer_without_a_network_has_no_address():
    assert rank(["127.0.0.1", "169.254.3.4"], route="0.0.0.0") == []
