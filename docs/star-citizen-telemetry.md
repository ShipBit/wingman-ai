# Star Citizen telemetry

Star Citizen 5.0 has a local, authenticated gRPC server for its own telemetry. Core reads it
(`services/sc_telemetry`) and hands the ship's and the pilot's state to skills through `self.wingman.sc_telemetry`.
Star Citizen Events reacts to it, next to the game log, and its `star_citizen_status` tool answers about the ship
and the pilot.

The original 4.10.2 schema, the rules for the quirks of the stream and the field test come from Mallachi's Star Citizen Telemetry
skill. His full report (every field, the warning lights, the quirks, what the API lacks):
https://github.com/Diftic/wingman-skills/blob/feat/sc-telemetry/sc_telemetry/TELEMETRY_REPORT.md

## Connecting to Star Citizen 5.0

Enable Game Telemetry in the game options. Core uses the secret `sc_telemetry_passphrase` and connects only to
`127.0.0.1` on the configured port (default 2942). The game and Core must use the same port and passphrase.
The passphrase goes in gRPC bearer metadata over an unencrypted local connection. Keep the port local.

Core authenticates with `ListTriggerableActions` before opening `TelemetryStream`. Menus may send no frames.
After spawning, expect around 20 frames per second. See [SDK sources and licence](../services/sc_telemetry/proto/README.md).
The Windows environment switch from earlier builds is removed only if Wingman recorded that it set it.

## What Core does with it

| File | Role |
|---|---|
| `service.py` | One reader for the process, the status for the client, events to every subscriber on its own queue |
| `reader.py` | The gRPC stream in its own thread; reconnects every few seconds, stops at once |
| `schema.py`, `schema.desc` | The message classes, built at runtime from the descriptor set (no generated `_pb2` code) |
| `normalize.py` | A frame to a flat state. Missing fields read as defaults; a value a newer game sends is kept as `unknown_<n>`; a part that cannot be read is left out, not the frame |
| `handler.py` | Smoothing, debouncing and the events, with the quirks from the field test |
| `events.py` | The event list, the report wording and a suggested cooldown per event |
| `health.py` | Whether a running game has telemetry, from its `Game.log` |
| `windows_env.py` | The Windows user variable (the only OS code) |

The status the client shows: `off`, `waiting` (nothing answers), `game_without_telemetry` (the game runs, its log has
no telemetry line: restart the launcher), `connected` (menus, loading), `live`, `incompatible` (the game answers in
a shape Wingman does not know: a game patch changed it) and `unavailable` (this build cannot read gRPC).

## Testing without the game

`scripts/sc_telemetry_fake.py` is a fake game on `127.0.0.1:2942`: it flies a short session (power on, take off,
a lock, hits, shields down, a quantum jump, a reward, low fuel, landing, going down, a respawn) at 20 frames a
second. Say you play Star Citizen and switch telemetry on in Settings > Star Citizen, then:

Set `SC_FAKE_PASSPHRASE` to a test value and use that same value in Wingman.

```bash
python scripts/sc_telemetry_fake.py                # telemetry alone
python scripts/sc_telemetry_fake.py --with-gamelog # and the game log, both sources at once
python scripts/sc_telemetry_fake.py --replay tests/star_citizen/sc_telemetry_fixtures/combat_2026-10-28.jsonl.gz
```

With `--with-gamelog` set the game folder to `~/SC-Fake`. The game log then reports the reward, the low fuel and
going down at the same moments as the telemetry: Star Citizen Events says each once, from the source picked in its
settings. `scripts/sc_gamelog_fake.py` plays the game log alone.

## Linux

Wine and Proton should share the host loopback interface. This has not been verified with 5.0.
