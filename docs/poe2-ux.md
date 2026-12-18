# Path of Exile 2 in Wingman: UX plan (2026-12-18)

Decided after a review from the player's side: players may know neither Wingman nor how Mobalytics, the PoE account and the game log fit together, most have several characters and builds, and setups range from laptops to ultrawide and multi-monitor. Simon's rules: explain once, in one place, then get out of the way; no "slop" descriptions (hint paragraphs, separators with "type here to start"); fit Wingman's wording and structure.

## Where things live

- **Settings › Path of Exile 2** (main window, next to Star Citizen; no own nav section) with three tabs:
  - **Setup** (default until done): the one explanation, as a checklist. Each row: title, one clause of benefit, status, one button. Done rows shrink to title + check. Above: "Each step is optional. Searching works without any of them." Below: a collapsed "What Wingman reads" disclosure with the statements GGG requires (Client.txt only, clipboard once per copy, preferences file read once on click and never written). That disclosure is the only home for such text.
    - Overlay · "Trade search over the game. {key} shows and hides it." · Try it
    - pathofexile.com · "One-click hideout travel, whispers, live search, ranked results." · Log in
    - Game log · "Your characters, levels and trade whispers." · switch
    - Copied items · "{copy} on an item prices it and finds better ones." · switch / Allow (macOS)
    - Build · "Gear searches and the tree coach follow the build you play." · Add build
    - Key bindings · "Wingman's commands press your own keys." · Import
    - (Windows only, when exclusive fullscreen is detected: "Use Windowed Fullscreen in the game's display options.")
  - **Characters** (default once set up): characters and their builds (below).
  - **Options**: the grouped options (below).
- **First-start step**: only the "I play Path of Exile 2" switch plus one line "Set up in Settings › Path of Exile 2". No feature switches there.
- **macOS permissions page** (`PermissionsPanel`): one more row, "Items copied in Path of Exile 2" (pasteboard), badge Optional, only when the player plays PoE2. The Setup row links there.
- **Overlay**: only what is done mid-game (search, results, build slots, tree coach, saved/live, whispers, character switch). No setup, login explanation or privacy copy. The welcome screen goes; the menu's "Setup…" becomes "Settings…" (opens the main window on the PoE2 page). "Reload trade data" goes.
- **Per Wingman**: only the skill toggles, as today.

## Characters and builds

```
Character { id, name, class, ascendancy?, level, league, source: log|import|manual,
            archived, tree: { allocated[], confirmed[], imported_from?, imported_at? }?,
            builds: Build[], active_build_id? }
Build     { id, title, source (url or PoB), stage, stages[], items, passives, skills, … }
active_character_id
```

- Replaces the single build and the global tree state (migrate both into one character, named after the imported character or "Character 1").
- **Discovery**: every character name in Client.txt (level-ups carry name, class, level) becomes a Character with source `log`; on first enable the existing Client.txt is scanned once. A Mobalytics character import creates or merges by name. League can't be read from the log: default to the current trade league, editable.
- **Auto-switch** (option, on): when the log shows another known character levelling or logging in, it becomes active; an unknown one is added and activated; the overlay shows a short toast "Now: Kessa · Mercenary 34".
- **Main window, Characters tab**: character cards (name, class + level, league, active marker; archive for old leagues) and per character its builds (title, site, stage picker, active radio), "Add build" (one field: link or PoB code), the tree line ("Imported from Mobalytics, 3 days ago · Import again").
- **Overlay header**: one chip `Kessa · Mercenary 34 ▾` replaces the league select and the max-level stepper; its popover lists characters, the active character's builds and stages, a max-level override (off by default) and "Manage…".
- **Voice**: switching character/build by name or class ("switch to my Mercenary"); if ambiguous the Wingman asks. The prompt block always carries one line: active character, level, league, build, stage.
- **Flow**: trade league = the character's league; max level = the character's level (live from the log) unless overridden; "gear for my build", build checks, the coach and the vendor regex use the active build; the coach's current tree is the character's. Without a character everything works as a free search with no level cap.
- **Tree**: confirming points as you take them is the default path, starting from the log's level; the Mobalytics import is an accelerator.

## Options (Options tab)

| Group | Option | Default |
|---|---|---|
| Trade | Listings | Instant buyout |
| Trade | Level limit follows the character | on |
| Overlay | Shortcut | Alt+T, rebindable |
| Overlay | Screen (auto = the game's screen), side, width, text size | auto, right, auto, 100 % |
| Overlay | Open after copying an item | on |
| Vendor window | Show voice searches in the vendor window | off |
| Notifications | Live-search hits: sound / notification | on / on |
| Notifications | Trade whispers: notification | on |
| Notifications | Wingman comments on purchases | on |
| Characters | Switch automatically from the game log | on |
| Game | Client.txt path (only when not found), key bindings (imported date · Import again; table behind "Show") | |

Hidden: rate limits, trade-data cache/reload, history length, page sizes.

## Overlay layout

- **Screen**: auto = the monitor holding the game window (fallback: the monitor under the cursor when the shortcut is pressed); manual pick when there are several monitors, including "a different screen than the game".
- **Side**: right (default) or left.
- **Width**: Compact 440, Standard 560, Wide 660 logical px; auto picks by screen width (< 1500 compact, ≤ 2200 standard, else wide), clamped to 40 % of the screen.
- **Ultrawide** (aspect > 2.2): inset to the edge of the centred 16:9 area, unless "Dock to the screen edge".
- **Text size**: 90/100/115/130 % zoom of the overlay webview.
- **Height**: full minus a margin.
- **Dragging** the header moves it; the position is remembered per monitor setup; "Reset position" in Options.
- **Vendor window**: same monitor as the overlay, left of centre, same text size.

## Wording

- Say what a control does, not how it works inside. No file names outside "What Wingman reads".
- One term per thing: overlay, vendor window, instant buyout, build, character, live search, log in, Wingman (the app), your Wingman (the voice companion).
- No hint under a control unless the label can't carry it; no empty-state body text; no reassurance in running UI.
- Errors: what happened, then what to do, short.
