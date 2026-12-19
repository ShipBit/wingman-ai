import base64
import hashlib
import json

import pytest
from google.protobuf import descriptor_pb2

from services.sc_telemetry.events import BASELINE
from services.sc_telemetry.field_events import EventData
from services.sc_telemetry.schema import PACKAGE, SCHEMA_FILE, message_classes, raw_frame
from services.sc_telemetry.updates import DataSource, load_schema


def test_schema_addition_is_only_visible_in_skill_view(tmp_path):
    files = descriptor_pb2.FileDescriptorSet.FromString(SCHEMA_FILE.read_bytes())
    response = next(m for f in files.file for m in f.message_type if m.name == "TelemetryStreamResponse")
    extra = response.field.add(name="test_counter", number=1000, type=4, label=1)
    content = files.SerializeToString()
    metadata = dict(
        format_version=1,
        revision=2,
        schema_package=PACKAGE,
        sdk_release="test",
        game_build="test",
        minimum_core_version="3.3.0",
        descriptor=base64.b64encode(content).decode(),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    (tmp_path / "schema.json").write_text(json.dumps(metadata))
    source = DataSource(tmp_path, lambda *_: None)
    value = 2**60 + 1
    frame = message_classes()[1].FromString(source.schema.response(test_counter=value).SerializeToString())
    assert "test_counter" not in raw_frame(frame)
    assert raw_frame(source.decode(frame))["test_counter"] == value
    extra.name = "different"
    response.field[0].number = 1234
    content = files.SerializeToString()
    metadata.update(descriptor=base64.b64encode(content).decode(), sha256=hashlib.sha256(content).hexdigest())
    with pytest.raises(ValueError):
        load_schema(json.dumps(metadata).encode())


def test_rule_absence_resets_hold_and_rearm():
    rule = dict(
        id="field.damage",
        group="telemetry_combat",
        path="vehicle.health",
        trigger="crosses_below",
        value=0.25,
        rearm=0.5,
        hold_s=1,
        text="Damage at {percent}%",
        cooldown_s=5,
    )
    events = EventData(dict(BASELINE, rules=[rule]), message_classes()[1])
    fired = []
    for t, health in enumerate([0.1, 0.6, 0.2, None, 0.1, 0.6, 0.2, 0.1, 0.2, 0.1, 0.4, 0.2, 0.2]):
        fired.extend(events.evaluate({"vehicle": {"health": health}}, {}, t))
    assert [(e.time, e.text) for e in fired] == [(7, "Damage at 10%")]


@pytest.mark.parametrize(
    "change",
    [
        {"path": "vehicle.imaginary"},
        {"text": "{value.__class__}"},
        {"action": "press"},
        {"cooldown_s": 0},
        {"group": "unknown"},
    ],
)
def test_bad_event_revision_keeps_last_valid(tmp_path, change):
    rule = dict(
        id="field.health",
        group="telemetry_combat",
        path="vehicle.health",
        trigger="changes",
        text="Health {percent}%",
        cooldown_s=10,
    )
    path = tmp_path / "events.json"
    path.write_text(json.dumps(dict(BASELINE, rules=[rule])))
    source = DataSource(tmp_path, lambda *_: None)
    valid = source.events
    assert valid is not None
    path.write_text(json.dumps(dict(BASELINE, revision=2, rules=[dict(rule, **change)])))
    source.activate()
    assert source.events is valid
