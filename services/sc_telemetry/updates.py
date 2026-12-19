"""Versioned telemetry data. A downloaded descriptor is used only for the skill view."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import aiohttp
from google.protobuf import descriptor_pb2, descriptor_pool, message_factory


from services.sc_gamelog.rules import _write_atomic
from services.sc_telemetry.schema import PACKAGE, SCHEMA_FILE
from services.system_manager import LOCAL_VERSION

URL = "https://raw.githubusercontent.com/ShipBit/wingman-star-citizen-data/main/telemetry/"
LIMIT = 1024 * 1024
BUNDLED_EVENTS = Path(__file__).with_name("events.json")
_ETAGS: dict[str, str] = {}
"""Per file, the ETag of the last download that was checked. Kept for the process: a Retry or a new passphrase
restarts the reader, and that must not fetch unchanged files again."""


def package(raw: bytes) -> dict:
    if len(raw) > LIMIT:
        raise ValueError("package too large")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("format_version") != 1:
        raise ValueError("unsupported format")
    if type(data.get("revision")) is not int or data["revision"] <= 0:
        raise ValueError("invalid revision")
    minimum = data["minimum_core_version"].split(".")
    if (
        len(minimum) != 3
        or not all(n.isdigit() for n in minimum)
        or tuple(map(int, minimum)) > tuple(map(int, LOCAL_VERSION.split(".")))
    ):
        raise ValueError("newer Core required")
    return data


def _check_subset(previous, current):
    for group in ("enum_type", "message_type", "nested_type", "field", "value", "service", "method"):
        names = {item.name: item for item in getattr(current, group, [])}
        for old in getattr(previous, group, []):
            new = names.get(old.name)
            if new is None:
                raise ValueError(f"missing {old.name}")
            if group == "field":
                keys = ("number", "type", "type_name", "label", "proto3_optional", "json_name")
                if any(getattr(old, k) != getattr(new, k) for k in keys):
                    raise ValueError(f"incompatible {old.name}")

                def oneof(parent, field):
                    return parent.oneof_decl[field.oneof_index].name if field.HasField("oneof_index") else None

                if oneof(previous, old) != oneof(current, new):
                    raise ValueError(f"changed oneof for {old.name}")
            elif group == "value" and old.number != new.number:
                raise ValueError(f"renumbered {old.name}")
            elif group == "method" and old != new:
                raise ValueError(f"changed RPC {old.name}")
            elif group in ("message_type", "nested_type"):
                if old.options.map_entry != new.options.map_entry:
                    raise ValueError(f"changed map {old.name}")
            _check_subset(old, new)


@dataclass(frozen=True)
class Schema:
    info: dict
    response: type


def load_schema(raw: bytes) -> Schema:
    data = package(raw)
    content = base64.b64decode(data["descriptor"], validate=True)
    if data["schema_package"] != PACKAGE or hashlib.sha256(content).hexdigest() != data["sha256"]:
        raise ValueError("wrong package or checksum")
    files = descriptor_pb2.FileDescriptorSet.FromString(content).file
    if not 1 <= len(files) <= 16 or len({f.name for f in files}) != len(files):
        raise ValueError("invalid descriptor files")
    pool = descriptor_pool.DescriptorPool()
    for f in files:
        if f.package != PACKAGE or f.syntax != "proto3":
            raise ValueError("unsupported schema")
        pool.AddSerializedFile(f.SerializeToString())
    new = {f.name: f for f in files}
    for old in descriptor_pb2.FileDescriptorSet.FromString(SCHEMA_FILE.read_bytes()).file:
        _check_subset(old, new[old.name])
    response = message_factory.GetMessageClass(pool.FindMessageTypeByName(f"{PACKAGE}.TelemetryStreamResponse"))
    info = {key: data[key] for key in ("sdk_release", "revision", "game_build")}
    if not all(isinstance(info[k], str) and 0 < len(info[k]) <= 64 for k in ("sdk_release", "game_build")):
        raise ValueError("invalid release metadata")
    return Schema(dict(info, source="downloaded"), response)


class DataSource:
    """Stage downloads on disk. Activate a matching schema and rules at a session boundary."""

    def __init__(self, directory: Path, log):
        self.directory = directory
        self.log = log
        self.schema = None
        self.events = None
        self.revisions = {}
        self.bad = directory / "rejected.json"
        self.failures = 0
        self.activate()

    def activate(self):
        """Take the highest valid revision of each file: the cached download, or for the events the copy this Core
        ships, so its field rules run without a download too."""
        from services.sc_telemetry.field_events import EventData
        from services.sc_telemetry.schema import message_classes

        self.failures = 0
        rejected = self._rejected()
        for name in ("schema", "events"):
            sources = [self.directory / f"{name}.json"]
            if name == "schema":
                sources.append(self.directory / "schema.previous.json")
            else:
                sources.append(BUNDLED_EVENTS)
            for path in sources:
                try:
                    raw = path.read_bytes()
                    revision = package(raw)["revision"]
                    if self.revisions.get(name, 0) >= revision:
                        continue
                    if name == "schema":
                        if revision in rejected:
                            continue
                        self.schema = load_schema(raw)
                    else:
                        cls = self.schema.response if self.schema else message_classes()[1]
                        self.events = EventData(package(raw), cls)
                    self.revisions[name] = revision
                except FileNotFoundError:
                    continue
                except Exception as error:
                    self.log(name, f"ignored invalid {name} file {path.name} ({type(error).__name__})")

    def _rejected(self) -> set[int]:
        """Schema revisions that failed to decode the game's frames. Never used again."""
        try:
            value = json.loads(self.bad.read_bytes())
        except (OSError, ValueError):
            return set()
        values = value if isinstance(value, list) else [value]
        return {v for v in values if type(v) is int}

    def decode(self, message):
        if self.schema is None:
            return message
        try:
            view = self.schema.response.FromString(message.SerializeToString())
            self.failures = 0
            return view
        except Exception:
            self.failures += 1
            if self.failures >= 3:
                revision = self.schema.info["revision"]
                self.schema = None
                self.events = None
                self.revisions.pop("schema", None)
                self.revisions.pop("events", None)
                try:
                    _write_atomic(self.bad, json.dumps(sorted(self._rejected() | {revision})).encode())
                except OSError:
                    self.log("schema", "could not persist rejected schema revision")
                # Back to the last downloaded revision that worked, else the bundled schema. The events follow it.
                self.activate()
                source = f"revision {self.schema.info['revision']}" if self.schema else "the bundled schema"
                self.log("schema", f"repeated schema decode failures, using {source}")
            return message

    async def refresh(self):
        from services.sc_telemetry.field_events import EventData
        from services.sc_telemetry.schema import message_classes

        while True:
            candidate = self.schema
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client:
                for name in ("schema", "events"):
                    try:
                        headers = {"If-None-Match": _ETAGS[name]} if name in _ETAGS else {}
                        async with client.get(URL + name + ".json", allow_redirects=False, headers=headers) as response:
                            if response.status != 200:
                                continue
                            etag = response.headers.get("ETag")
                            raw = bytearray()
                            async for chunk in response.content.iter_chunked(65536):
                                raw.extend(chunk)
                                if len(raw) > LIMIT:
                                    raise ValueError("oversized download")
                        data = package(raw)
                        path = self.directory / f"{name}.json"
                        revision = self.revisions.get(name, 0)
                        if path.exists():
                            try:
                                revision = max(revision, package(path.read_bytes())["revision"])
                            except (ValueError, KeyError, TypeError):
                                pass
                        if data["revision"] <= revision:
                            if etag:
                                _ETAGS[name] = etag
                            continue
                        if name == "schema":
                            if data["revision"] in self._rejected():
                                continue
                            candidate = load_schema(raw)
                            if path.exists():
                                # The revision before stays as the fallback should this one fail on the game's frames.
                                await asyncio.to_thread(_write_atomic, self.directory / "schema.previous.json", path.read_bytes())
                        else:
                            EventData(data, candidate.response if candidate else message_classes()[1])
                        await asyncio.to_thread(_write_atomic, path, raw)
                        if etag:
                            _ETAGS[name] = etag
                    except Exception as error:
                        self.log(name, f"update unavailable ({type(error).__name__})")
            await asyncio.sleep(1800)
