# Overlay Clock

A floating digital clock for Linux Mint Cinnamon on X11. Keep the time above your windows, place it behind them, or let it slide away until you move the pointer to a screen edge.

![The same time with a square dark background, a translucent rounded background, and a light pill-shaped background](clock-styles.png)

**Version 2.4** adds an optional background with independent color, transparency, margins and rounded corners. The background starts off so an upgrade preserves your existing layout.

## Install or update

Download [OverlayClock-2.4.py](OverlayClock-2.4.py) or extract the release archive. Open a terminal in the folder containing the script and run this as your regular user.

```bash
/usr/bin/python3 ./OverlayClock-2.4.py --install
```

The installer places the clock at `~/overlay-clock.py`, adds **Overlay Clock** to the application menu and opens the settings window. Save any pending changes before updating. The installer restarts the installed clock and keeps your saved preferences.

To try the clock before installing, run `/usr/bin/python3 ./OverlayClock-2.4.py --settings`. This uses the same preferences as the installed clock. If a copy is already running, its settings window opens.

### Requirements

Use a composited X11 desktop with Python 3.8 or newer, GTK 3, PyGObject, Pango and Cairo. Native Wayland window positioning is outside the scope of this release. If the Python bindings are missing on Linux Mint, install them with the system package manager.

```bash
sudo apt install python3-gi python3-cairo python3-gi-cairo gir1.2-gtk-3.0 gir1.2-pango-1.0
```

### Start at login

The installer leaves existing startup entries alone. On a new installation, open **Startup Applications**, add a custom command and name it **Overlay Clock**. To get the full command for your account, run the line below and paste its output into the command field.

```bash
printf '/usr/bin/python3 "%s/overlay-clock.py"\n' "$HOME"
```

Skip this step if an entry already launches the clock. Leave off `--settings` at login.

## Open settings

- Right-click the clock or open **Overlay Clock** from the Mint menu.
- With click-through enabled, point at the visible clock and hold **Ctrl + Shift** for one second without clicking.
- If the clock is hidden or transparent, run `~/overlay-clock.py --settings`.

Changes appear on the desktop as you edit. **Save** writes them to disk. **Cancel** or **Esc** restores the previous settings. **Reset to Defaults** takes effect permanently only after you save.

## Customize the clock

| Tab | Controls |
| --- | --- |
| **Appearance** | Choose the font, style, point size, text color and text transparency. Show or hide seconds. |
| **Background** | Turn on **Enabled**, choose a fill color, set transparency, adjust each margin and choose a corner radius. |
| **Position** | Select a display and one of nine anchors. Fine-tune X and Y in pixels, trim vertical padding or lock the position. |
| **Behavior** | Choose the window layer or auto-hide. Set the screen edge and hide delay, and decide whether clicks pass through. |

### Recreate the examples

The examples above use Noto Sans Regular at 40 pt with fully opaque text. The percentages below specify **transparency**. At 0% the fill is solid. At 100% it is invisible.

| Style | Text | Background | Transparency | Top / bottom | Left / right | Radius |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Square | `#D3F9EF` | `#091623` | 5% | 10 px | 18 px | 0 px |
| Rounded | `#FFFFFF` | `#111827` | 30% | 10 px | 18 px | 14 px |
| Pill | `#243C47` | `#FFFAED` | 13% | 12 px | 28 px | 100 px |

The four margins measure the space **inside** the background, from the visible digits to each edge. Each accepts 0–256 px. The radius accepts 0–256 px and is limited to half the shorter side when drawn. A large value gives a pill shape. If you choose a large radius, leave enough room on the left and right for the digits.

**Background transparency** affects only the fill. The margins stay in effect even at 100% transparency. Turn off **Enabled** to return to the text-only layout without losing your background settings.

### Position and auto-hide

- Drag the clock with the left mouse button when click-through and **Lock position** are off. With settings closed, releasing the mouse button saves the position.
- The X and Y offsets place the outer clock box relative to its anchor. For a clock flush with the top edge, choose a top anchor and set Y to 0. With a background, set **Top margin** to 0 too if the digits should reach the edge. For text only, enable **Trim vertical padding**.
- In **Auto-hide** mode, close settings to start hiding. Move the pointer to the chosen screen edge in line with the clock to reveal it. For a clock at the bottom right that hides downward, use the bottom edge near the right corner.
- If a selected monitor is disconnected, the clock temporarily falls back to the primary display.

## Files and recovery

These are the default locations. Custom XDG configuration and data directories are respected.

| File | Purpose |
| --- | --- |
| `~/overlay-clock.py` | Installed executable |
| `~/.config/overlay-clock/settings.json` | Saved settings shared across versions |
| `~/.config/overlay-clock/original.py` | First pre-existing script backed up during an update, if available |
| `~/.config/overlay-clock/previous-*.py` | Additional backups from later updates |
| `~/.config/overlay-clock/start.log` | Output from launches performed by the installer |
| `~/.local/share/applications/overlay-clock-settings.desktop` | Application menu entry |

If an update fails to open the settings window, the installer attempts to roll back that update. To restore the **first backed-up script** manually, run the following command. It removes the settings launcher and keeps your preferences. This requires an existing `original.py` backup.

```bash
~/overlay-clock.py --restore
```

To check whether the clock affects a Cinnamon panel, save and close settings, then run `~/overlay-clock.py --panel-test`. It reads the panel preferences, pauses the running clock for 15 seconds and starts it again. It leaves the panel preferences unchanged.
