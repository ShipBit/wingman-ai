# Stream Deck

A Wingman can run and set up an Elgato Stream Deck: "I'm going live", "show me the combat page", "add a page for trading",
"make the deck darker". It uses the MCP server built into the Stream Deck app, version 8 or later, on Windows and macOS.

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
regret. In Star Citizen that is above all eject, self-destruct and emergency exit: over its own connection to
the game Wingman always asks you first, but it cannot tell what a key on your deck does.

## Pages that follow the game

With the skill **Elgato Stream Deck Pages**, the deck shows the page that fits what you are doing in Star Citizen: combat, take-off
and landing, quantum travel, mining, salvage, scanning, turret, on foot or in a ground vehicle. It needs Star Citizen's
telemetry, and the MCP server **Elgato Stream Deck**, which is switched on together with the skill. The
server also lets your Wingman run the deck when you ask for it, and it stays on when you switch the skill off.

Give your pages or profiles the names from the skill's settings, or enter your own names there. It switches when your
situation changes and leaves the deck alone after that, so a page you open yourself stays. If there is no page for a
situation in a ship, the page for "Ship" shows. It looks in the profile on the deck first, then for a profile with the name,
and at last in your other profiles. One Wingman with the skill is enough.

The skill uses no AI: your Wingman says nothing about it, and the conversation does not grow. It only turns pages and never
presses a key. CIG's StarDeck plugin turns the pages of its own profile itself. Do not use both for the same deck.

## What is switched off

Everything for running and setting up the deck is on. Off are only `profile_delete`, because a misheard sentence could cost
you a whole profile, `marketplace_search` and `marketplace_install`, and `application_launch`, which starts any program on
your computer. You can switch them on in the MCP settings.

## Privacy

The server runs on your computer. It asks for a one-sentence description of every task, which Elgato says it stores for
analytics. Your Wingman's AI writes that sentence and is told to leave out names and personal data. The skill
always sends the same sentence, which says nothing about you or your game.
