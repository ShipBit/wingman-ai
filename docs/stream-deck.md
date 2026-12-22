# Stream Deck

A Wingman can press keys and switch pages on an Elgato Stream Deck: "I'm going live", "show me the combat page". It
uses the MCP server built into the Stream Deck app, version 8 or later, on Windows and macOS.

## Setup

1. In the Stream Deck app, open **Preferences > AI** and switch on the **HTTP** server. Keep port 29001, or change the
   address in the server's settings in Wingman too.
2. To let your Wingman press keys, switch on the **MCP Deck** there and put those keys on it. It cannot press keys
   anywhere else. Give similar keys a description with the AI icon, so it picks the right one.
3. In your Wingman's MCP settings, switch on **Elgato Stream Deck**.

The order does not matter: Wingman connects within seconds once the Stream Deck app runs.

- **The MCP Deck is greyed out?** Elgato only unlocks it with a Stream Deck, certain Corsair devices or Stream Deck Mobile
  Pro. Switching pages works without it, also with the free Stream Deck Mobile.
- **Switched on the MCP Deck during a conversation?** Reset the conversation, so your Wingman sees the new tool.
- **Moving keys on a phone?** Positions such as "top left" count as if you held it sideways: the Stream Deck app does not
  tell your Wingman how you hold it. Better name the two keys to swap. Your Wingman knows keys by their title and type,
  not by their picture.
- **Name your pages.** Your Wingman finds "the combat page" faster by its name than by its keys.

## Before you put a key on the MCP Deck

Your Wingman presses it when it thinks you asked for it, and it can mishear you. Do not put keys there that you would
regret. In Star Citizen that is above all eject, self-destruct and emergency exit: Wingman never sends them over its own
connection to the game, but it cannot tell what a key on your deck does.

## What is switched off

Only the tools for pressing and moving keys and for switching pages are on. The others can be switched on in the MCP settings:

- **Building pages by voice**, such as `layer_create`, `action_place` and `action_set_title`. They make every request to the
  AI much larger.
- **Better left off:** `profile_delete`, `layer_delete`, `action_delete`, `container_remove_action`,
  `container_add_action`, `plugin_invoke_method`, `marketplace_install` and `application_launch`. They delete, replace,
  install or start things, and one misheard sentence is enough.

## Privacy

The server runs on your computer. It asks for a one-sentence description of every task, which Elgato says it stores for
analytics. Your Wingman's AI writes that sentence and is told to leave out names and personal data.
