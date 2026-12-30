# Star Citizen telemetry

Star Citizen 5.0 has a local, authenticated gRPC server for its own telemetry. Core reads it
(`services/sc_telemetry`) and hands the ship's and the pilot's state to skills through `self.wingman.sc_telemetry`.
Star Citizen Events reacts to it, next to the game log, and its `star_citizen_status` tool answers about the ship
and the pilot. The cockpit shows it on screen: [The Star Citizen cockpit](star-citizen-cockpit.md).

## Setup

1. In Wingman, open **Settings > Star Citizen**, switch on **Telemetry** and agree.
2. Do you use Game Telemetry with another tool already? Then you are done: Wingman takes the passphrase from the game.
   Otherwise click **Set up**. Wingman switches Game Telemetry on in every installed version (LIVE, PTU, ...).
3. Restart Star Citizen if it was running. Data comes once you have spawned.

By hand: switch on Game Telemetry in the game's options under Comms. If Wingman does not find the passphrase, copy it to
**Game passphrase** under **Advanced** in Wingman's Star Citizen settings.

### The passphrase

The game has one passphrase for all tools. It makes it when Game Telemetry is switched on for the first time and saves it
in the player's profile, `<version>/USER/Client/<n>/Profiles/default/attributes.xml`, as `GameTelemetryPassphrase`.
`server.game.telemetry.passphrase` in `<version>/user.cfg` sets it as well: the game copies it over the profile at
every start, so a line that stays there undoes **Regenerate** each time.

- Wingman reads both files of every version and never replaces a passphrase it finds there: every other tool would lose
  its connection. It makes one only for a game that has none.
- When the game refuses the passphrase, for example after **Regenerate** in the game, Wingman looks again every few
  seconds and tries the ones the game has not refused yet. The one that works becomes Wingman's.
- A passphrase Wingman wrote to `user.cfg` leaves that file again once the game has saved one in the profile. A line of
  the player's own stays.
- **Set up** writes only what is missing to `user.cfg`. It never switches the game's actions off.

**Game actions** are a switch of their own. With it, your commands can use the game's own actions, such as the lights,
instead of key presses. [More below](#actions-and-data-updates).

The original 4.10.2 schema, the rules for the quirks of the stream and the field test come from Mallachi's Star Citizen Telemetry
skill. His full report (every field, the warning lights, the quirks, what the API lacks):
https://github.com/Diftic/wingman-skills/blob/feat/sc-telemetry/sc_telemetry/TELEMETRY_REPORT.md

## Connecting to Star Citizen 5.0

Core uses the secret `sc_telemetry_passphrase` and connects only to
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
| `situation.py` | What the player is doing: the mode (on foot, ship, turret, ground vehicle), the situation (combat, quantum, landing) and the finer activity. The cockpit, the events and the skills all use this one verdict |
| `live.py` | Every value named and formatted for people, with CIG's field catalog; computed only while a cockpit asks |
| `performance.py` | How the game runs: one sample a second of its debug statistics, for trends |
| `cockpit.py` | What the cockpit shows besides the instruments: the game log, one list of events, the alerts |
| `simulator.py`, `simulator_control.py` | The scenes played without the game, and their timeline |
| `preview.py` | Sample values for each mode and situation, for the cockpit editor |
| `game_settings.py` | Reads what each game version has set: telemetry on or off, the passphrase |
| `setup.py` | Switches telemetry on in the game's `user.cfg` |
| `updates.py`, `field_events.py` | Newer telemetry data from the data repository, and the small event language in it |
| `windows_env.py` | The Windows user variable |

Outside that folder: `services/cockpit_library.py` keeps the user's cockpits for every screen, `services/obs_remote.py` puts
them into OBS, `services/lan_address.py` finds the address for a tablet.

The status the client shows: `off`, `waiting` (nothing answers), `game_without_telemetry` (the game runs, its log has
no telemetry line, check the in-game setting), `connected` (menus, loading), `live`, `incompatible` (the game answers in
a shape Wingman does not know: a game patch changed it) and `unavailable` (this build cannot read gRPC).

## How the game runs

With **Game Telemetry Debug Info** on in the game's options (`server.game.telemetry.debug.displayinfo`), the game adds
its debug statistics to every frame and refreshes them about once a second: frame rate and frame time, main thread,
render thread and GPU time, video memory, ping, packet loss, data rates, the server's frame rate, frame times and
hitches, the shard and the universe clock. The option is off by default, and Wingman does not switch it.

- The live view has them in the group `performance`. No panel shows the group by itself: a tile shows a value where
  the player puts one.
- Core keeps one sample a second of each number for ten minutes, also in the menus and on loading screens, and starts
  again when the game does or when the statistics were gone for more than half a minute.
  `GET /sc-telemetry/trends?seconds=60` returns the sample times once and each number's values at those times, with
  what it is now, its lowest, average and highest. A value the game left out is `null`: a trend shows a gap there,
  never a zero. `state` is `reporting`, `off` (telemetry without the statistics: the option is off) or `no_game`.
- `marks` names the moments the player came onto another shard, told by the shard's id. After more than half a minute
  without statistics, for example a long load between two shards, the new history starts without a mark.
- A skill reads the same with `self.wingman.sc_telemetry.performance(seconds)`. Star Citizen Events answers questions
  about it ("what is the server frame rate?", "which shard am I on?").
- The simulator sends the statistics too, with a server that stumbles for a few seconds every minute.

Not yet seen from the live game: whether the server's hitch count keeps growing or starts again each second. The
value is passed on as the game sends it.

## Passphrases, files and providers

`passphrase_missing` means the Wingman secret is empty. `passphrase_pending` means the game is listening
but the probe is unavailable. For `passphrase_wrong`, check the passphrase and save or retry.
An authentication lockout backs off without replacing a stored secret.

Typing the passphrase in by hand never edits the game folder. The automatic setup backs up each environment's `user.cfg` once,
as `user.cfg.before-wingman.bak` (the file as it was before Wingman first changed it; later setups keep it).
It keeps the passphrase Wingman has, or generates one, the same for all environments. It writes that passphrase in plain
text to each file and stores it in Wingman's local secrets file. A file that holds the settings already stays untouched;
if one file cannot be written, all are restored. Keep backups private.
Game actions are always written, on or off: with them off in Wingman, the setup switches them off in the game too, also
when the player had switched them on there. Restart the game to test the result. Precedence over existing profile settings still
needs verification in LIVE and PTU.

The reader and instrument history run locally. A skill can pass reports, mission text or names to the configured
language and speech providers. Review those providers and the [SDK terms](../services/sc_telemetry/proto/LICENSE)
before using external services. Treat in-game text as untrusted data.

## Actions and data updates

Choose an action in the command editor. The list is the one the game gave last, so commands can be set up while the
game is not running. Hold times are milliseconds, up to 10000. A rejected or rate-limited input stops the sequence,
and the Wingman says why in its own words and language, never as a status code.

A step can have an action and a key or a mouse input. That input is then the fallback, never used as well: it runs only when the
game cannot be asked (game actions off, no connection, a refused passphrase, an action gone in a patch) or when a skill,
not the player, started the command. When the game
says no on purpose (too fast, a menu, on foot) or does not answer in time, nothing is pressed or clicked: on foot `I` would open
the inventory instead of switching the thrusters. Steps one after another combine actions and keys, as in the
Computer's launch and landing sequences:

```yaml
- name: Headlights On
  actions:
    - sc_action:
        action_name: v_lights_on
        # hold_ms: 500   only for an action the game lets you hold
      keyboard:          # the fallback, never pressed as well
        hotkey: l
```

A fallback of several steps, like Alt Gr + R, starts with the key that is held down. Everything up to the step that
releases that key again belongs to it and is skipped when the game did the action:

```yaml
- name: Flight Ready
  actions:
    - sc_action:
        action_name: v_flightready
      keyboard:
        hotkey: alt gr
        press: true
    - wait: 0.55
    - keyboard:
        hotkey: r
        hold: 0.1
    - keyboard:
        hotkey: alt gr
        release: true
```

The game answers OK when it accepted an action, not when it did it: a few it accepts and ignores. No key follows then.
Try an action in the game before you put it in front of a key that works.

Main power and thrusters are not switched off through the game while the ship is above a planet and not landed: it would
fall. In a command with several steps they are not switched off anywhere in flight. In space, a command of its own
may do it. The key is not pressed either.

The shipped Computer's power, gear, VTOL, decoupled and light switches have
both; the 3.3.0 migration adds the actions to existing configs and keeps every key the user set. Flight Ready
followed with 3.3.5.

The three that cannot be undone (`v_eject`, `v_emergency_exit`, `v_self_destruct`) always need a yes to a question, also
when the player asked for them. Any other command does the same with `confirm: true` ("Ask first" in the client). The shipped Computer has it on for Jettison Cargo, where the player can switch it off.

The game's actions need the player's own order, as CIG's SDK terms ask. A command that a skill starts by itself runs
its keys, clicks and other steps as ever, but never sends a game action: with a step that has nothing else, the
Wingman asks first. It can offer one pending question, asked in character and in its spoken language. A spoken answer counts only once the question has been said to the end; when it could not be
said (no voice, volume 0), only the Yes/No buttons in the chat answer it. A short yes or no counts in English,
German, French and Spanish, also with the Wingman's name ("Computer, ja bitte"), and a bare yes goes to the Wingman
that asked. Anything else drops the question and is handled as a new request. A yes just after the window closed is
answered with "too late"; much later it is a new request. A changed seat, ship or stream invalidates the question.
After a yes the Wingman says in its own words that it is done, or why it did not run. The model is told in a note what it asked and what happened.

Core looks for new data every 30 minutes at [ShipBit's data repository](https://github.com/ShipBit/wingman-star-citizen-data).
New telemetry revisions take effect on connection. The bundled descriptor continues to decode built-in events.
The separate skill view can expose new fields after validation. Repeated decoding failures fall back to the
downloaded revision before it, else to the bundled view, and the failing revision is never used again. The descriptor checksum detects corruption. It is not a signature.
See the [skill API](../skills/README.md#selfwingmansc_telemetry--star-citizens-own-telemetry-live) for access.

## Testing without the game

The quickest way is the simulator in the cockpit: it feeds Core directly and needs neither the game nor telemetry switched
on. It takes game actions as well and answers like the game, but not every action changes something in it: the
ejection seat, the emergency exit and the self-destruct are accepted without an effect.

To test the connection itself, use the fake game.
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

## Field checks

The terminal inspector connects directly to the game and asks for its passphrase without echoing it.
It never sends actions. It logs selected gauges and event IDs. Use a new file for each recording.

```sh
python scripts/sc_telemetry_inspect.py --port 2942
python scripts/sc_telemetry_inspect.py --record local-flight.jsonl.gz
python scripts/sc_telemetry_inspect.py --replay local-flight.jsonl.gz --events services/sc_telemetry/events.json
```

Recordings contain raw telemetry, including handles, balances and contract details. Keep them private.
Compare LIVE and PTU against the official viewer at the main menu, during a seat change, after regenerating a
passphrase, while tracking a new contract, and before and after a quantum jump. Check actions separately in
the game with a deliberate input. Verify optional fuel and altitude at zero and when absent.
