"""What the telemetry keeps through gaps, menus, bad downloads and an absent game."""

import asyncio
import base64
import hashlib
import json

from google.protobuf import descriptor_pb2

from services.sc_telemetry.events import BASELINE
from services.sc_telemetry.handler import Handler
from services.sc_telemetry.normalize import normalize
from services.sc_telemetry.schema import PACKAGE, SCHEMA_FILE, message_classes
from services.sc_telemetry.setup import BACKUP_NAME, Setup
from services.sc_telemetry.updates import DataSource
from tests.star_citizen.gamelog import until


def test_a_place_is_a_change_after_a_gap_without_one():
    handler = Handler()

    def frame(jurisdiction):
        location = {"jurisdiction": {"display_name": jurisdiction}} if jurisdiction else {}
        return {"actor": {"state": {"location": location}}}

    fired = []
    for t, place in enumerate(["Hurston", None, "Crusader", None, "Crusader", "Hurston"]):
        fired += [(e.type, e.data.get("place")) for e in handler.update(frame(place), t)]
    assert fired == [("jurisdiction_changed", "Crusader"), ("jurisdiction_changed", "Hurston")]


def test_landed_the_radar_reads_zero_metres():
    def state(landed):
        return normalize({"vehicle": {"state": {"flight": {
            "state": {"is_landed": landed}, "instruments": {"altitude": 900}}}}})

    assert state(True)["derived"]["radar_valid"] is True
    assert state(False)["derived"]["radar_valid"] is False


def test_setup_keeps_one_backup_of_the_file_before_wingman(tmp_path):
    live = tmp_path / "LIVE"
    live.mkdir()
    original = b"r_displayInfo = 1\n"
    (live / "user.cfg").write_bytes(original)
    for _ in range(3):
        Setup(str(tmp_path), ["LIVE"], False).write()
    assert [p.name for p in live.glob("*.bak")] == [BACKUP_NAME]
    assert (live / BACKUP_NAME).read_bytes() == original


def _schema(revision):
    files = descriptor_pb2.FileDescriptorSet.FromString(SCHEMA_FILE.read_bytes())
    content = files.SerializeToString()
    return json.dumps(dict(
        format_version=1, revision=revision, schema_package=PACKAGE, sdk_release="test", game_build="test",
        minimum_core_version="3.3.0", descriptor=base64.b64encode(content).decode(),
        sha256=hashlib.sha256(content).hexdigest(),
    ))


def test_a_schema_that_fails_on_the_game_falls_back_to_the_last_one_that_worked(tmp_path):
    (tmp_path / "schema.previous.json").write_text(_schema(2))
    (tmp_path / "schema.json").write_text(_schema(3))
    source = DataSource(tmp_path, lambda *_: None)
    assert source.schema.info["revision"] == 3

    class Broken:
        def SerializeToString(self):
            raise ValueError("does not decode")

    for _ in range(3):
        source.decode(Broken())
    assert source.schema.info["revision"] == 2
    for _ in range(3):
        source.decode(Broken())
    assert source.schema is None  # then the bundled schema
    assert json.loads((tmp_path / "rejected.json").read_text()) == [2, 3]
    assert DataSource(tmp_path, lambda *_: None).schema is None  # never used again


def test_the_bundled_field_rules_run_without_a_download(tmp_path):
    source = DataSource(tmp_path, lambda *_: None)
    assert source.events is not None and source.events.config["revision"] == BASELINE["revision"]


def test_field_rules_are_never_skipped_on_a_slow_frame(monkeypatch):
    from services.sc_telemetry import field_events
    from services.sc_telemetry.field_events import EventData

    rule = dict(id="field.hull", group="telemetry_combat", path="vehicle.health", trigger="crosses_below",
                value=0.5, rearm=0.8, text="Hull {percent}%", cooldown_s=5)
    events = EventData(dict(BASELINE, rules=[rule]), message_classes()[1])
    ticks = iter(range(10**6))
    monkeypatch.setattr(field_events.time, "perf_counter", lambda: next(ticks))  # every frame far over budget
    fired = []
    for t, health in enumerate([0.9, 0.4]):
        fired += events.evaluate({"vehicle": {"health": health}}, {}, t)
    assert [e.text for e in fired] == ["Hull 40%"] and events.slow_frames == 2


def test_the_game_is_noticed_quickly_however_long_nothing_listened(telemetry, monkeypatch):
    from services.sc_telemetry import reader as reader_module
    from tests.star_citizen.telemetry import FakeGame

    monkeypatch.setattr(reader_module, "RETRY_S", (30.0,))
    monkeypatch.setattr(reader_module, "NOTHING_LISTENS_S", 0.1)
    monkeypatch.setattr(reader_module, "LAUNCH_WINDOW_S", 0.0)  # long after Core started
    monkeypatch.setattr(reader_module, "CONNECT_TIMEOUT_S", 0.1)
    port = FakeGame.free_port()
    monkeypatch.setattr(reader_module, "ADDRESS", f"127.0.0.1:{port}")

    async def run():
        await telemetry.apply_settings(True, "", passphrase="test")
        try:
            await asyncio.sleep(0.5)  # several attempts while nothing listens: no backoff builds up
            game = FakeGame(port=port)
            try:
                await until(lambda: game.calls == 1, seconds=3)
            finally:
                game.stop()
        finally:
            await telemetry.stop()

    asyncio.run(run())
