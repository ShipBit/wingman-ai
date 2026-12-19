"""The telemetry message classes, built at runtime from the bundled schema.

See proto/README.md for the SDK version and rebuild command.
Building the classes from it, instead of shipping generated `_pb2` modules, keeps the service independent of the
protobuf version Wingman happens to have: generated code refuses to load on a runtime version mismatch.
The classes live in their own descriptor pool, so they never clash with another library's messages.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from google.protobuf import descriptor_pb2, descriptor_pool, json_format, message_factory

SCHEMA_FILE = Path(__file__).with_name("schema.desc")
PACKAGE = "sc.game.telemetry.v1"
SERVICE = f"{PACKAGE}.GameTelemetryService"
STREAM_METHOD = f"/{SERVICE}/TelemetryStream"


@lru_cache(maxsize=1)
def schema_pool() -> descriptor_pool.DescriptorPool:
    files = descriptor_pb2.FileDescriptorSet.FromString(SCHEMA_FILE.read_bytes())
    pool = descriptor_pool.DescriptorPool()
    for file_proto in files.file:
        pool.AddSerializedFile(file_proto.SerializeToString())
    return pool


def message_class(name: str) -> type:
    descriptor = schema_pool().FindMessageTypeByName(f"{PACKAGE}.{name}")
    return message_factory.GetMessageClass(descriptor)


def message_classes() -> tuple[type, type]:
    return message_class("TelemetryStreamRequest"), message_class("TelemetryStreamResponse")


def raw_frame(message) -> dict:
    """Preserve optional absence and exact integer values, including uint64."""
    from google.protobuf.descriptor import FieldDescriptor

    result = json_format.MessageToDict(
        message, preserving_proto_field_name=True, always_print_fields_with_no_presence=True
    )

    def convert(data, descriptor):
        for name, value in data.items():
            field = descriptor.fields_by_name[name]
            many = field.is_repeated if hasattr(field, "is_repeated") else field.label == FieldDescriptor.LABEL_REPEATED
            if field.message_type:
                for child in value if many else [value]:
                    convert(child, field.message_type)
            elif field.cpp_type in (FieldDescriptor.CPPTYPE_INT64, FieldDescriptor.CPPTYPE_UINT64):
                data[name] = list(map(int, value)) if many else int(value)

    convert(result, message.DESCRIPTOR)
    return result


def to_dict(message) -> dict:
    """The frame as a dict with the schema's field names. Fields at their default value (0, false, "") are left
    out, int64 values come as strings, and an enum value the schema does not know comes as its number."""
    return json_format.MessageToDict(message, preserving_proto_field_name=True)
