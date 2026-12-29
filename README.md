# myreminder

A fork of [Queryminder](https://github.com/diegogarber/queryminder) by Diego Garber, built around a
**daily list with deadlines** that several computers share. What it adds:

- **Deadlines** that repeat every day, Monday to Friday, or happen once.
- **Nagging**: from the deadline on, the whole card (or the minimized tile) flashes until you mark the
  item done. There is no snooze, and a missed day stays overdue.
- **Shared file**: several computers can use one `.md` file on a NAS.
- **Choose how it's shown**: right-click → *Display as* → *Card*, *Small tile*, *Taskbar* or *Compact
  taskbar* (half the width) on any of your monitors. Remembered per computer.
- **Taskbar strip** (Windows): a slim strip over the empty
  part of that taskbar shows the next item, what follows and how many are left today, and flashes when
  something is late. Click its box to mark the item done, or the rest of it to open the card above it.
  Drag it along the taskbar, or drag its left edge to change the width. It lies *over* the taskbar, so
  window buttons can end up under it, and it hides while something is full screen on that monitor.
- **Adjustable size**: drag the bottom-right corner. Items that don't fit scroll with the mouse wheel.
  Double-click the corner (or right-click → *Automatic size*) to fit the card to the list again.
- **Position per monitor setup**: the card returns to its place when a monitor comes back.
- **Retro paper (dark)** skin.

<p align="center">
  <img src="docs/screenshots/paper-dark.png" alt="Dark skin" width="300">
  <img src="docs/screenshots/paper-dark-late.png" alt="Flashing because an item is late" width="300">
</p>

### Setting a time

End the item with `by` and a time, in the add field or with right-click → *Edit…*:

| Type | Result |
|---|---|
| `exercise by 11am` | every day |
| `take vitamin (by 9:30pm) mon-fri` | Monday to Friday (also `weekdays`) |
| `call bank by 15:00 once` | one time only |
| `move nest by monday 12pm` | one time, on that day |
| `renew passport by jan 5 3pm` | one time, on that date (also `1/5 3pm`, `2027-01-05 3pm`) |
| `pay rent by friday` | one time, by the end of that day |

- `noon` and `midnight` (end of the day) work too. `by 9` doesn't: it could be AM or PM, so the item is
  added without a time.
- Days: `today`, `tomorrow`, `monday` or `mon` (the next one), or a date; before or after the time.
- If the time already passed today, an item without a day starts on its next day. Upcoming items are greyed out.
- Right-click a timed item to change how it repeats or to remove its time. Timed items are sorted by
  deadline and can't be dragged, snoozed or moved to Rest.
- Ticking an item missed on an earlier day leaves today's deadline open if it is still to come.

### Sharing the file between computers

1. On each computer: install Python 3, clone this repo and start the card (see *Start* below).
2. Choose the same file everywhere, e.g. `\\nas\share\todos.md`.

Marking something done on one computer stops the flashing on the others within a second or two. If the
NAS can't be reached, the card keeps its last list and keeps flashing, but changes aren't saved. Skin
and position are per computer. Use the same version everywhere: after a `git pull`, restart the card.

The package and settings folder are still called `queryminder`, to keep merging upstream easy.

## Queryminder

Always-on-top desktop card for the `## Today` (and, collapsed, `## Rest`) sections of a Markdown to-do file.
The first run asks which `.md` file to use (pick one, or type a new name to create it
with the three sections); right-click → *Change backing file…* switches later.

<p align="center">
  <img src="docs/screenshots/paper.png" alt="Retro paper skin" width="300">
  <img src="docs/screenshots/dalek.png" alt="Dalek skin" width="300">
  <img src="docs/screenshots/terminal.png" alt="Terminal skin" width="300">
  <img src="docs/screenshots/lcars.png" alt="LCARS skin" width="300">
</p>

- **Start**: double-click `start-queryminder.cmd` on Windows or `start-queryminder.command` on macOS (needs Python 3 on PATH; on macOS with Homebrew also `brew install python-tk@3.15`, matching your Python version).
- **Right-click** on macOS: right button or control-click.
- **Click an item** → done (moved to `## Done`, stays visible struck-through today). Click it again to undo.
- **`+ add item…`** at the bottom → type, Enter. If it already exists in Rest/Done it is moved back instead of duplicated.
- **`REST (n) ▸`** → show/hide the Rest list (click a Rest item to complete it).
- **Right-click an item** → Move to Rest/Today, Snooze until… (a day of the coming week, or *Pick date…* for a calendar; adds `⏳ YYYY-MM-DD`; on that day it moves to Today by itself), Edit…, Delete.
- **Top-right tab** or **double-click the header** → shrink to a tile; click the tile to restore. **Drag** the header to move.
- **Right-click** → Undo done, Skins (incl. Dalek), Reload, Open file, Change backing file…, Clean done items (visual only), Exit.
- **Drag an item** up/down to re-order it (click without dragging = done).
- Edits made in Obsidian show up within a second.

One-off file override (not remembered): `python -m queryminder --file "D:\path\todos.md"`.
Autostart on Windows: `Queryminder.lnk` in `shell:startup` launches it at login; delete it to stop.

Autostart on macOS: save this as `~/Library/LaunchAgents/com.queryminder.plist` with your paths, then run `launchctl load` on it (`launchctl unload` and delete it to stop):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.queryminder</string>
  <key>ProgramArguments</key>
  <array><string>/opt/homebrew/bin/python3</string><string>-m</string><string>queryminder</string></array>
  <key>WorkingDirectory</key><string>/path/to/queryminder</string>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
```

Docs: [scope](docs/SCOPE.md) · [architecture](docs/ARCHITECTURE.md). Tests: `python -m unittest -v`.

## License

Licensed under the GPL-3.0. See [LICENSE](LICENSE).
