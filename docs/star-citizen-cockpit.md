# The Star Citizen cockpit

The cockpit shows what Star Citizen reports about your ship and your pilot, live, on tiles you arrange yourself. It
changes its layout with what you do: on foot, in a ship, in a turret, in a ground vehicle, and again for combat, quantum
travel, take-off and landing. It runs in Wingman, in windows of its own, on a tablet or phone, and in OBS.

It needs Star Citizen's telemetry. See [how to switch it on](star-citizen-telemetry.md#setup). Telemetry and cockpit are on
the unstable update channel for now.

## Try it without the game

Open the cockpit and click **Start the simulator**. If telemetry is still off, the cockpit asks for it first; you can say later. It plays scenes such as a flight, a fight, a quantum jump
or a walk outside, and the cockpit, your Wingmen and every other screen react as if the game sent them. Pause it,
jump along its timeline or repeat one step while you arrange your tiles. When you start the game while the
simulator runs, the simulator switches itself off. Switch it on again and it stays on, also next to the running game:
the cockpit and your Wingmen then get the simulator's data, not the game's, until you switch it off or restart the game.

## Your own cockpit

- **Edit** (the pencil) lets you move, resize, add and remove tiles, and change what a tile shows. Everything can be undone.
- The dropdown at the top left holds your cockpits. A tablet or a second screen can have one of its own, with a grid that
  fits it.
- The **Cockpit Store** has cockpits other players made. Use one as it is, or make a copy and change it.

Wingman keeps your cockpits on your computer, and every screen shows the same ones: change a tile on the tablet, and it
changes in the app too.

## In a window of its own

In the dropdown, click the arrow next to a cockpit. You can open several windows, one per cockpit. A cockpit that already
has a window comes to the front instead of opening twice. The windows close with Wingman.

## On a tablet or phone

1. Connect the device to the same network as your computer.
2. In the cockpit, open **Other screens**.
3. Under **Tablet and phone**, scan the code with the device's camera, or type the address into its browser.

Nothing to install and no login. Wingman has to run on your computer.

- **The page does not open?** Your computer may have several addresses, for example from a VPN: pick another one
  next to the code. If none works, your firewall blocks Wingman: allow it for private networks. Guest Wi-Fi
  often keeps devices apart.
- **No network address found?** Your computer is not connected to a network. Connect it and open **Other screens** again.
- **The browser warns that the page is not secure?** It is a plain `http` address, because it never leaves your network.
- **Who can see it?** Anyone in the same network who knows the address, and they can change your cockpits too. Use it at home,
  not in a public Wi-Fi, and do not forward the ports 5173 and 49111 in your router.

## In OBS

1. In OBS, open **Tools > WebSocket Server Settings** and tick **Enable WebSocket server**. Wingman reads the port and the
   password from OBS's settings on this computer; there is nothing to copy.
2. In the cockpit, open **Other screens**.
3. Click **Overlay** for all of it, **All tiles** for one source per tile, or a single tile. It lands in the scene you have open;
   in studio mode, in the preview.

The background is transparent, so these addresses are for OBS only: in a browser the page behind shows. A source you
moved or resized in OBS keeps its place when you send it again. With the WebSocket server off, drag an entry into OBS
instead, or copy its address into a browser source. OBS has to run on the same computer as Wingman for this.

One source with the whole cockpit costs your computer less than many sources with one tile each.

- **The source stays empty?** Start OBS again once. On a Mac this can be needed the first time.
- **Black on Linux?** OBS's browser waits for the system keyring. Unlock it (KWallet on KDE) and start OBS again, or start OBS
  with `--password-store=basic`.

Outside the app, cockpits carry a small Wingman AI mark on the free plan.

## Speed

A cockpit that nobody sees stops asking for data. Each one on screen is drawn on its own, so close windows and
OBS sources you do not need if your computer is busy with the game.
