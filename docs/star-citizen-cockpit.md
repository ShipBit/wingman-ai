# The Star Citizen cockpit

The cockpit shows what Star Citizen reports about your ship and your pilot, live, on tiles you arrange yourself. It
changes its layout with what you do: on foot, in a ship, in a turret, in a ground vehicle, and again for combat, quantum
travel, take-off and landing. It runs in Wingman, [on a second monitor](#on-a-second-monitor),
[on a second PC, tablet or phone](#on-a-second-pc-tablet-or-phone), and [in OBS](#in-obs).

It needs Star Citizen's telemetry. See [how to switch it on](star-citizen-telemetry.md#setup).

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

<a id="in-a-window-of-its-own"></a>

## On a second monitor

For another monitor on the same computer you need no network, only a window. Open the dropdown at the top left and click
the arrow next to a cockpit (**Own window**), then drag the window over. You can open several, one per cockpit. A cockpit
that already has a window comes to the front instead of opening twice. The windows close with Wingman.

<a id="on-a-tablet-or-phone"></a>

## On a second PC, tablet or phone

Any device with a browser can show the cockpit. Wingman runs only on the computer you play on: nothing to install on the
other one, and no login.

1. Connect both to the same network.
2. On the computer you play on, open the cockpit and click **Other screens** (the monitor with a phone).
3. Under **Tablet and phone**, scan the code with the device's camera. On a second PC, type the address into the browser,
   exactly as it stands there.

**A different cockpit on each device:** pick one in the dropdown at the top left of that device. The others keep theirs.

### The page does not open

Go through these on the computer you play on, in this order:

1. **Try another address.** With a VPN, for example, your computer has several. They are next to the code under
   **Other screens**.
2. **Check the network.** A guest Wi-Fi often keeps devices apart. Put both into your normal network.
3. **Set the network to private** (Windows). Open **Settings > Network & internet**, then **Ethernet**, or **Wi-Fi** and your
   network. Under **Network profile type**, select **Private network**. Do this only at home.
4. **Let Wingman through the firewall** (Windows):
   1. Open **Windows Security > Firewall & network protection > Allow an app through firewall**.
   2. Click **Change settings**.
   3. Find `WingmanAI` and `WingmanAiCore`. The second one may be listed as `wingmanaicore.exe`. Tick the box in front of both,
      and **Private** behind them.
   4. One is missing? Click **Allow another app** and pick `WingmanAI.exe` or `WingmanAiCore.exe` from the folder Wingman is
      installed in, usually `C:\Program Files\WingmanAI`. Then tick **Private** for it.
   5. Click **OK** and load the page again.

With another firewall, or on Linux, allow incoming TCP connections to the ports 5173 and 49111 from your own network.

### Good to know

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
