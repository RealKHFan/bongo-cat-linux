# Bongo Cat on Linux

An unofficial helper that makes the Steam game **Bongo Cat** work properly on Linux through Proton. With it, the cat is see-through, reacts to your typing in other apps and to your controller, and can be clicked.

This project is not affiliated with Bongo Cat or its developers. It doesn't modify the game; it only adds small helpers that run next to it.

| Problem under Proton | What fixes it |
|---|---|
| Black box instead of a see-through background | Bongo Cat's own **Transparency Fix** (F3), which works on Proton Experimental |
| The cat ignores typing in other apps | the **key bridge** (`keyreader.py` + `keybridge.exe`) |
| The cat can't be clicked | the **click fix** (inside `keybridge.exe`) |
| Controller presses don't count, especially while a game or Big Picture uses Steam Input | the key bridge reads your **controller** too |

---

## Will it work on my PC?

**Tested on:** Bazzite (KDE Plasma 6, Wayland), native Steam, Proton Experimental.

**Should work on:** any Linux desktop that runs Steam with Proton Experimental. That includes:

- Arch, Fedora, Ubuntu, Mint, openSUSE, SteamOS Desktop Mode and others
- KDE or GNOME, on Wayland or X11

**You need:**

- Steam with **Proton Experimental**.
- `python3`, which almost every distro already has.
- Your password once, so the installer can add you to the `input` group.

**Untested:** Flatpak Steam. The installer offers the permission it needs.

**Won't work:** Steam Deck Game Mode, or any other gamescope session. Desktop overlays can't be shown there, so use Desktop Mode.

---

## Install

### Step 1: Download

On this page, click **Code → Download ZIP** and extract it. Or clone it:

```
git clone <this repository's URL>
```

### Step 2: Run the installer

Open a terminal inside the downloaded folder. In most file managers you can right-click an empty spot and choose **Open Terminal Here**. Then run:

```
bash install.sh
```

Answer **Y** to its questions. The installer does four things:

- Copies everything to `~/.local/share/bongo-bridge/`.
- Adds you to the `input` group so the key bridge can read your keyboard. It asks for your password. On a Steam Deck, set a password first with `passwd`.
- If you use Flatpak Steam, lets Steam see the bridge folder.
- Prints your **launch options line** and saves it to `~/.local/share/bongo-bridge/LAUNCH-OPTIONS.txt`.

### Step 3: Log out and back in

Only needed if the installer said so. The `input` group only takes effect in a new session.

### Step 4: Check that your keyboard can be read

```
python3 ~/.local/share/bongo-bridge/keyreader.py --test
```

Type a few letters. You should see `tap  left paw` and `tap  right paw`, one line per key. Got a controller? Press a few buttons too: you should see lines like `controller  LB / L1 -> left paw`. Press **Ctrl+C** to stop.

If it says *permission denied*, go back to Step 3.

### Step 5: Use Proton Experimental

In Steam, right-click **Bongo Cat → Properties → Compatibility**. Tick **Force the use of a specific Steam Play compatibility tool** and choose **Proton Experimental**.

### Step 6: Set the launch options

In **Properties → General → Launch Options**, paste the line from `LAUNCH-OPTIONS.txt`. It looks like this:

```
/home/YOURNAME/.local/share/bongo-bridge/bongo-launch.sh %command%
```

Copy it exactly. It must start with a `/`, or the game closes immediately.

### Step 7: First launch, then press F3

Launch Bongo Cat. On the very first launch, Steam may say the game is already running. If so, press **Stop** and launch again.

As soon as you see the cat, press **F3** once. That turns on Bongo Cat's Transparency Fix: the background becomes see-through, and the click fix can make the cat clickable.

If nothing happens, Alt+Tab to Bongo Cat (or click its taskbar entry) and press F3 again.

You only need F3 this once. From the second start on, the launcher switches the Transparency Fix on for you before every launch (see [Why the launcher edits Bongo Cat's settings](#why-the-launcher-edits-bongo-cats-settings)).

### Step 8: Go through Bongo Cat's setup

Click through the setup screens. When it asks **whether your window is transparent, answer No**.

- Answering **Yes** switches Bongo Cat to a mode Proton can't display, and the cat vanishes on the next start.
- Pressing **F3 a second time** switches the fix off and the cat disappears. Just close and relaunch Bongo Cat: the launcher switches it back on.

### Step 9: Check, then back up

Check that everything works:

- Type in another app. The cat should tap along.
- Click the cat. It should respond, and clicks beside the cat should still reach whatever is behind it.

Once it works, back up this state:

1. Close Bongo Cat.
2. In Steam, go to Bongo Cat → **Properties → Installed Files → Browse**.
3. Go up two folders to `steamapps`, then open `compatdata`.
4. Copy the folder `3419430` and name the copy `3419430-good`.

If the cat ever disappears, delete `3419430` and rename `3419430-good` back to `3419430`.

---

## Keeping the cat on top (KDE)

If the cat keeps disappearing behind other windows, Wine's "always on top" isn't enough: plenty of other windows claim the same thing, and the panel outranks it anyway. KWin can put the cat in a higher stacking layer, which settles it.

```
python3 ~/.local/share/bongo-bridge/keep-cat-on-top.py
```

That adds a single KWin window rule for Bongo Cat and reloads KWin. Your existing window rules are backed up first and left alone.

| Command | What it does |
|---|---|
| `keep-cat-on-top.py` | above every ordinary window and the panel |
| `keep-cat-on-top.py --fullscreen` | above fullscreen windows too |
| `keep-cat-on-top.py --remove` | undo it |
| `keep-cat-on-top.py --dry-run` | show the change without saving |

To do it by hand instead: System Settings → Window Management → Window Rules → **Add New...**, set Window class to **Exact Match** and `steam_app_3419430`, then **Add Property... → Layer** and set it to **Force** + **Notification**.

If **Layer** isn't in the property list, your Plasma is older than 6. Use **Keep above → Force → Yes** instead; it's weaker, but it's what's available.

Thanks to **Euroson** on the Steam guide for working out that the stacking layer is the thing to change.

---

## Controllers

Controller presses count automatically, no setup needed. That includes while another game or Steam Big Picture uses Steam Input, wired or Bluetooth, and controllers streamed in through Sunshine/Moonlight.

| You press | Paw |
|---|---|
| D-pad, LB, LT, View/Select/Share, left stick click | left |
| A/B/X/Y (Cross/Circle/Square/Triangle), RB, RT, Menu/Start/Options, right stick click, Guide/PS | right |

Every button counts as its own tap, so pressing three at once counts three. Moving the sticks doesn't count; otherwise just walking around in a game would count non-stop.

**Leave Bongo Cat's own Controller Support option off.** Under Proton it only sees your controller while no other game is using it through Steam Input, which is exactly when you'd want it most. If you switch it on anyway, the bridge notices and leaves controllers to Bongo Cat, so nothing counts twice (see `CONTROLLER` under Settings).

The bridge also hides controllers from Bongo Cat itself. Bongo Cat doesn't need them, since the bridge counts your controller, and this keeps it out of the controller coming and going that Steam Input does for every game you open or close. Your keyboard and mouse aren't affected.

---

## Updating

1. Close Bongo Cat.
2. Download the new version and run `bash install.sh` again. Your settings are kept.
3. Leave your launch options as they are.

---

## Settings

Open `~/.local/share/bongo-bridge/config.env` in a text editor, change a value, save, and relaunch Bongo Cat.

| Setting | Values | What it does |
|---|---|---|
| `KEY_BRIDGE` | `1` / `0` | Cat reacts while you type in other apps |
| `MOUSE_CLICKS` | `paw` (default), `real`, `off` | `paw`: every click in another app taps a paw, so it counts on the counter. `real` replays it as an actual click, which is **not recommended**: Bongo Cat then also presses whatever button was last under your mouse on the cat, such as a chest. |
| `CLICK_MODE` | `always` (default), `hover`, `off` | `always` makes the cat always clickable. `hover` only makes it clickable while the mouse is over it and respects Gaming Mode, but doesn't work during Bongo Cat's first-time setup. |
| `TRANSPARENCY_FIX` | `on` (default), `keep`, `off` | `on` switches Bongo Cat's Transparency Fix on before every start. `keep` only stops the game from resetting it after Steam's Stop. `off` leaves the game's settings alone. |
| `HIDE_CONTROLLERS` | `auto` (default), `off` | `auto` hides controllers from Bongo Cat itself (the bridge counts them instead). Skipped while Bongo Cat's own Controller Support is on. `off` lets Bongo Cat see controllers again. |
| `CONTROLLER` | `auto` (default), `on`, `off` | `auto` counts controller presses, unless Bongo Cat's own Controller Support is switched on (then Bongo Cat counts them itself). `on` always counts them here, `off` never. |
| `TRANSPARENCY_MODE` | `off` | Only for GE-Proton experiments; leave it `off` |
| `BRIDGE_PORT` | `47811` | Only change it if a log says the port is in use |

---

## Troubleshooting

Logs are in `~/.local/share/bongo-bridge/`: `keyreader.log`, `keybridge.log`, `prelaunch.log` and, in hover mode, `mousecatcher.log`.

**Reporting a problem?** Run this and attach the file it saves to your Desktop. It only reads files, and blanks out your user name and Steam ID:

```
python3 ~/.local/share/bongo-bridge/bongo-diagnose.py
```

| Problem | Fix |
|---|---|
| Game closes right away | The launch options path is wrong. Paste it again from `LAUNCH-OPTIONS.txt`; it must start with `/`. |
| "Already running" on the first launch | Press **Stop** and launch again. |
| Steam still shows Bongo Cat as running after you used its Shut down | Update the bridge (re-run `bash install.sh` from a fresh download). `keybridge.log` should end with *Bongo Cat has quit - stopping keybridge too*. |
| Black box, invisible cat or unclickable cat since the November 2026 update | Update this bridge (re-run `bash install.sh`). The update made Bongo Cat switch its Transparency Fix off after every Steam Stop; the launcher now switches it back on. |
| Black background | Close and relaunch Bongo Cat. If it's still black, check `prelaunch.log`, then Alt+Tab to Bongo Cat and press **F3** once. |
| Cat can't be clicked | The Transparency Fix must be on, so press **F3**. `keybridge.log` should then say *click fix: made window ... clickable*. |
| Cat vanished | Close and relaunch Bongo Cat first: the launcher switches the Transparency Fix back on. If it's still gone, restore `3419430-good` (Step 9), or delete `compatdata/3419430` and redo Steps 7–8. |
| Cat invisible for another reason | Press **F8** right after launching. Once the cat is focused, **F1** resets its position. |
| Cat hides behind other windows or the panel | Run `keep-cat-on-top.py` (see above). |
| Mashing many keys only counts a few taps | Update to the current version: older ones sent every key as one of two letters, which Bongo Cat could only count twice. |
| Mouse clicks elsewhere don't count | Set `MOUSE_CLICKS=paw` in `config.env`. |
| Chests open by themselves, or menu buttons get pressed | You're on `MOUSE_CLICKS=real`. Set it to `paw`. |
| Clicking the cat sometimes does nothing | Update the bridge (the click fix now reacts within 5 ms instead of 50). If it still happens, `keybridge.log` shows how often Bongo Cat turns click-through back on. |
| Controller presses don't count | Update the bridge (re-run `bash install.sh`), then relaunch. `keyreader.log` should list *listening to controller: ...*. If it says Bongo Cat's own Controller Support is on, switch that option off in Bongo Cat. If your controller isn't listed at all, check it with `keyreader.py --test` (Step 4). |
| After a stream or another game ends, the cat ignores the mouse: no headpats, the menu and F3 do nothing (taps still count) | The bridge works around this since Dec 2026: update, then restart Bongo Cat. When the monitors change (Sunshine starting or ending a stream, a game closing), Wine could leave its cursor "cage" up: an invisible window it grabs the mouse with while it holds the cursor in an area. While the cat had focus, all mouse input then went to that cage and none reached Bongo Cat. `mousecatcher.py` now takes the cage down whenever it goes up, and `keybridge.exe` releases the cursor hold in Wine. If it still happens, run `python3 ~/.local/share/bongo-bridge/mousecatcher.py --unclip`, click the cat within 30 seconds, and open an issue with what it printed and `keybridge.log`. |
| Controller presses count twice | Bongo Cat's own Controller Support is on and `CONTROLLER=on`. Set `CONTROLLER=auto`, or switch Bongo Cat's option off. |
| Cat doesn't react to typing elsewhere | If `keyreader.log` says *permission denied*, redo Steps 2–3. If `keybridge.log` doesn't exist, the launch options aren't set. |
| Something acts strange in a menu | Restart Bongo Cat. |
| "steamwebhelper is not responding" | That's Steam itself. Choose **Restart Steam**. |

---

## How it works

**Transparency.** Bongo Cat's Transparency Fix fills the background with one key colour. Wine turns that colour into a cut-out window shape.

Why not GE-Proton? GE-Proton 11-6 has its own transparency patch, but with it Bongo Cat's window became completely invisible.

**Typing.** On Linux, Wine only receives keys while one of its own windows is focused, so Bongo Cat can't hear you type in other apps.

- `keyreader.py` reads your keyboard from `/dev/input`. It only forwards which half of the keyboard you hit, never the key itself: every key that is down gets its own letter from that side's pool of 26, handed out in turn, so the letter says nothing about what you pressed.
- Giving each key its own letter is what makes mashing work. Bongo Cat counts a tap per key, so if everything mapped to one letter per side, 30 keys at once would only ever count as 2 taps.
- Proton starts `keybridge.exe` inside Bongo Cat's prefix, using Proton's `PROTON_REMOTE_DEBUG_CMD` hook, and stops it when the game closes.
- `keybridge.exe` replays each tap with `SendInput()` as a full press, short hold, release. The hold matters: a game that checks key state once a frame would miss a press and release that happen in the same instant.
- Mouse clicks in other apps become paw taps, and count on the counter just like a click. They are held back for 60 ms first: if you clicked the cat itself, Wine sees that click directly and the paw tap is dropped, so nothing counts twice.
- Why not replay real clicks? Bongo Cat is a Unity game that reads raw mouse input. A replayed click reaches its interface at Wine's last known cursor position, which is wherever your mouse last was over the cat, no matter where your real mouse is. In practice that kept opening the left chest. Hiding the window from the click doesn't help, because Unity checks the position itself. `MOUSE_CLICKS=real` is still there for anyone who wants it.
- While you type directly into Bongo Cat's own window, forwarding pauses so presses aren't counted twice.

**Controllers.** When a game uses Steam Input, Steam hides your real controller and gives a virtual copy only to the focused game. Bongo Cat, sitting in the background, never sees a press.

- `keyreader.py` reads the real controller from `/dev/input` instead, next to the keyboard, and turns buttons, d-pad and triggers into paw taps the same way as keys. Analog triggers count once per pull, with a little slack so a resting finger doesn't count.
- Steam Input's virtual copy (`28de:11ff`) is skipped, so a press isn't counted twice. Other virtual controllers, such as Sunshine's, are read normally.
- Some setups also turn controller buttons into key presses. Those echoes are ignored for 50 ms after a controller press.
- `prelaunch.py --query-controller` checks, read-only, whether Bongo Cat's own Controller Support is on, which is what `CONTROLLER=auto` goes by. It reads the *SDL enabled* line Bongo Cat writes to its own log on every start, and falls back to its saved settings.
- Bongo Cat doesn't need to see controllers, and Steam Input adds and removes a virtual controller for every game you open or close. So `prelaunch.py` hides controllers from Bongo Cat: it switches off the three ways Wine's controller driver finds them (`Enable SDL`, `DisableHidraw`, `DisableInput`). The driver creates its virtual keyboard and mouse before reading those switches, so typing and clicking keep working.

**Clicking.** Bongo Cat marks its window as click-through and only lifts that while it sees the mouse over the cat. On Wayland it can't see the mouse over normal Linux apps, so the cat stays unclickable.

With the Transparency Fix on, the see-through area is already a real hole in the window. So `keybridge.exe` simply removes the click-through mark. Clicks on the cat reach Bongo Cat, and clicks on the see-through area pass through to whatever is behind it.

`CLICK_MODE=hover` instead runs `mousecatcher.py`. It places an invisible window on the cat's outline so Bongo Cat can notice the mouse itself, which keeps Gaming Mode working.

**Input hooks and the cursor cage.** Windows passes every click and key through a chain of low-level hooks, newest first. `keybridge.exe` re-installs its hooks every 3 seconds to stay first, so it sees all real input before Bongo Cat's own hook. It passes everything on, so Bongo Cat keeps counting. It also counts the raw input that reaches Wine (what Unity reads), next to the window messages its hooks see, and logs both once a minute. When Wine holds the cursor in an area, it maps an invisible window over that area and grabs the mouse on it, and every mouse event goes to whichever thread grabbed. Bongo Cat never needs that, and a stale cage left over from a monitor change starved it of all mouse input. So `keybridge.exe` writes the cage's X11 id to `clip-window`, logs Wine's monitor layout when it changes, and releases any hold smaller than the whole screen, while `mousecatcher.py` unmaps the cage whenever it is up. Unmapping it ends the grab in X, even when the Wine thread holding it doesn't respond.

**Quitting.** Proton only tells Steam the game has ended once every program in Bongo Cat's Wine has ended, and `keybridge.exe` is one of them. So `keybridge.exe` watches Bongo Cat's process and quits about 5 seconds after Bongo Cat does, and Bongo Cat's own Shut down ends the session in Steam too. A restart of Bongo Cat within those 5 seconds is followed instead. If it can't find Bongo Cat's process at all, it keeps running, as before.

### Why the launcher edits Bongo Cat's settings

Since its November 2026 update, Bongo Cat checks at startup whether it was closed properly last time, and if not, it switches its Transparency Fix off. Its own log says so on every start:

```
TransparentWindow | Previous session did not quit cleanly. Resetting the transparency fix to its default.
```

Until the December 2026 bridge update, Bongo Cat's own Shut down left Steam showing it as running, so on Linux you closed it with Steam's **Stop** button. That always counts as an unclean quit, so every start came up with a black box, an invisible cat, or a cat that can't be clicked. Shut down works properly now, but Stop still happens, so the launcher keeps guarding against it.

Before each start, `prelaunch.py` changes exactly two values in Bongo Cat's saved settings (the registry file `user.reg` in its Proton prefix): it marks the last session as closed properly and switches the Transparency Fix back on. It waits until Wine has fully shut down, so the change can't be overwritten, and keeps a one-time backup at `user.reg.before-bongo-bridge`. Set `TRANSPARENCY_FIX=off` in `config.env` to switch this off.

To hide controllers from Bongo Cat, it also sets three values, plus a marker value, under `System\CurrentControlSet\Services\winebus` in the prefix's `system.reg`, with a backup at `system.reg.before-bongo-bridge`. With `HIDE_CONTROLLERS=off`, or while Bongo Cat's own Controller Support is on, it removes exactly those values again. Values it didn't set are never touched.

---

## Files in this repository

| File | What it is |
|---|---|
| `install.sh` | Installer and updater |
| `bongo-launch.sh` | Steam launch wrapper: starts the helpers, then the game |
| `config.env` | Default settings (copied on first install only) |
| `keyreader.py` | Linux side of the key bridge: keyboard, mouse and controller (pure Python, no extra packages) |
| `keybridge.c` | Source of the Windows side: key replay + click fix |
| `keybridge.exe` | `keybridge.c`, compiled |
| `mousecatcher.py` | Optional hover-mode helper (uses the system's libX11/libXext) |
| `keep-cat-on-top.py` | Optional: one KWin rule so the cat stays above other windows (KDE) |
| `prelaunch.py` | Runs before every start: undoes Bongo Cat's "unclean quit" reset of its Transparency Fix, hides controllers from Bongo Cat, and tells the launcher whether Bongo Cat's own controller support is on |
| `bongo-diagnose.py` | Collects logs and settings into one file for bug reports (read-only) |
| `build-helper.sh` | Rebuilds `keybridge.exe` from source |
| `uninstall.sh` | Removes the installed files |

### Building keybridge.exe yourself

You don't have to trust the included binary. Run this to rebuild it:

```
bash build-helper.sh
```

It uses a local MinGW compiler if you have one, otherwise a temporary Fedora container through podman or docker.

The manual equivalent is:

```
x86_64-w64-mingw32-gcc -O2 -s -mwindows -o keybridge.exe keybridge.c -lws2_32
```

The included binary's SHA-256 is `0951574a8324f2ee71a2fe89995147e0c1f7cd63026edf1700f5415837bc9d17`. Your own build may differ byte-for-byte if you use a different compiler version.

---

## Privacy and safety

- Your actual keys never leave `keyreader.py`. It sends only which side of the keyboard you hit, as the next free letter from that side's pool, and only to your own machine. The letter carries no trace of the key you pressed.
- The same goes for controllers: only which side gets a paw tap is forwarded, never which button. Sticks, motion sensors and touchpads aren't read at all.
- `keybridge.exe` only ever presses the letters A–Z and the left mouse button. No modifiers, no function keys, no shortcuts.
- To track down the unclickable-cat bug, `keybridge.log` notes where on screen your clicks on Bongo Cat's own window land, which window Wine hands them to, and when F1–F12 reach Bongo Cat. It never notes letters or what you type elsewhere.
- The click fix only changes the click-through flag of windows that use Bongo Cat's Transparency Fix.
- Being in the `input` group lets any program running as you read keyboard input. Tools like Input Remapper need the same access. To leave the group again, run `sudo gpasswd -d $USER input` and log out.
- In `CLICK_MODE=always`, Bongo Cat's Gaming Mode can no longer block clicks on the cat. Use `hover` if you rely on Gaming Mode.

---

## Uninstall

Run:

```
~/.local/share/bongo-bridge/uninstall.sh
```

Then clear Bongo Cat's launch options in Steam.

---

## License

MIT. See [LICENSE](LICENSE).
