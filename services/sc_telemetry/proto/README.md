# Star Citizen SDK sc-5.0.4

The two unchanged protobuf files come from [CIG's SDK](https://github.com/cig-oss/starcitizen-sdk/tree/sc-5.0.4/crates/sc-telemetry-proto/proto).
The Star Citizen Developer Terms and Licence in LICENSE apply to these files and the compiled descriptor. See NOTICE.
The descriptor includes imports. Rebuild from this directory with

```sh
python -m grpc_tools.protoc -I. --include_imports --descriptor_set_out=../schema.desc sc/game/telemetry/v1/api.proto
```

`fields.toml` is CIG's field catalog from the same release
([`crates/sc-field-catalog/fields.toml`](https://github.com/cig-oss/starcitizen-sdk/tree/sc-5.0.4/crates/sc-field-catalog/fields.toml)), unchanged,
under the same terms. Core reads its labels, units and display rules for the live telemetry view
(`services/sc_telemetry/live.py`); the formatting itself is Wingman's own.
