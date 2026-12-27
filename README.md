# myreminder

A fork of [Queryminder](https://github.com/diegogarber/queryminder) by Diego Garber, built around a
**daily list with deadlines** that several computers share. What it adds:

- **Deadlines**: type `exercise by 11am` or `take vitamin (by 9pm)`. It repeats every day; end with
  `weekdays` for Monday to Friday, or `once` for a single time. If the time already passed today, it starts tomorrow.
- **Nagging**: from the deadline on, the whole card (or the minimized tile) flashes until you mark the
  item done. There is no snooze, and a missed day stays overdue. Right-click an item to make it one
  time only or to remove its time.
- **Shared file**: put the `.md` file on a NAS and choose it on every computer. Marking something done
  on one stops the flashing on all of them. If the NAS can't be reached, the card keeps the last list.
- **Position per monitor setup**: the card returns to its place when a monitor comes back.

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
