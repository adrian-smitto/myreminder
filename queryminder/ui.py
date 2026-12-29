"""Tkinter UI: an always-on-top, borderless to-do card.

Interaction summary
  * left-click an item        -> mark done, move it to "## Done" (Today or Rest)
  * type in the bottom field  -> Enter adds to the top of "## Today" (duplicate-aware)
  * "REST (n)" heading         -> show / hide the Rest list
  * top-right button          -> collapse to a small tile / restore
  * drag the header or tile   -> move the window (position is remembered)
  * right-click an item       -> move, snooze, edit, delete (+ the regular menu)
  * right-click anywhere      -> menu: add, undo, reload, open file, skins, exit
"""

from __future__ import annotations

import datetime as dt
import math
import random
import subprocess
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass
from typing import Callable

from . import compat, macos, model, monitors, picker, settings as settings_mod, taskbar
from .datepicker import DatePicker
from .model import REST, TODAY, Completion, TodoError, TodoItem
from .skins import ANIMATIONS, MASCOTS, SKINS, Frame, Skin, get_skin
from .store import Snapshot, TodoFile
from .worker import Worker

TRANSPARENT = compat.TRANSPARENT  # root background: see-through
POLL_MS = 1000
TOPMOST_EVERY = 5  # polls
COMPLETE_DELAY_MS = 450  # strike-through animation before the item moves
PLACEHOLDER = "add item…  e.g. exercise by 11am"
FLASH_MS = 600  # overdue flashing: colour swap interval (keep well under 3 flashes per second)
STRIP_MS = 100  # how often the taskbar strip checks that it is still on top
STRIP_WIDTH, STRIP_GAP = 560, 110  # px; the gap leaves room for the clock
COMPACT = "|compact"  # display mode suffix: the strip at half the width
OFFLINE_AFTER = 4.0  # s without an answer from the file's disk / NAS
REST_MAX_H = 200  # px before the Rest list scrolls
DEFAULT_WIDTH, MIN_WIDTH, MIN_LIST_H = 300, 220, 30  # card width / Today list height, unscaled px
DATE_HINT = "pick a day · Enter / Esc"


@dataclass(frozen=True)
class DoneRow:
    """An item done today. ``completion`` is set if the app moved it to Done (undo = move back);
    None if it was ticked in place inside ## Today (undo = untick)."""

    item: TodoItem
    completion: Completion | None


def _today_iso() -> str:
    return dt.date.today().isoformat()


def _stardate() -> str:
    """Playful TNG-style stardate: 1000 units per year since 1900, e.g. 126802.7."""
    d = dt.date.today()
    days = 366 if d.year % 4 == 0 and (d.year % 100 != 0 or d.year % 400 == 0) else 365
    return f"{(d.year - 1900) * 1000 + (d.timetuple().tm_yday - 1) * 1000 / days:.1f}"


def _today_label() -> str:
    return dt.date.today().strftime("%a %b %d").upper()


def _short_date(d: dt.date) -> str:
    """``Wed 28``; adds the month when it is not the current month."""
    label = f"{d:%a} {d.day}"
    today = dt.date.today()
    return label if (d.year, d.month) == (today.year, today.month) else f"{label} {d:%b}"


def _descendants(w: tk.Widget) -> list[tk.Widget]:
    return [w] + [d for c in w.winfo_children() for d in _descendants(c)]


class _Missing(OSError):
    """The to-do file is gone although its folder can be reached."""


def _check(file: TodoFile):
    """Poll job (worker thread): the file's signature, or why there is none."""
    sig = file.signature()
    if sig is None:
        if file.path.parent.is_dir():
            raise _Missing(str(file.path))
        raise OSError(f"can't reach {file.path.parent}")
    return sig


def _clip(text: str, n: int = 30) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"

class App:
    def __init__(self, root: tk.Tk, todo_file: TodoFile, settings: dict):
        self.root = root
        self.file = todo_file
        self.settings = settings
        self.skin: Skin = get_skin(settings.get("skin"))
        if compat.IS_MAC:  # Aqua's default scale depends on the Tk version: pin it so fonts match px()
            root.tk.call("tk", "scaling", 96 / 72)
        self.s = max(1.0, root.winfo_fpixels("1i") / 96.0)  # DPI scale for pixel sizes
        # Size chosen with the corner grip (unscaled px). No list height = as tall as the items need.
        width, list_h = settings.get("width"), settings.get("list_h")
        self.width = self.px(max(MIN_WIDTH, width) if isinstance(width, int) else DEFAULT_WIDTH)
        self._list_height: int | None = None  # as last rendered
        self.list_h: int | None = self.px(max(MIN_LIST_H, list_h)) if isinstance(list_h, int) else None

        self.items: list[TodoItem] = []  # pending, shown first
        self.done_rows: list[DoneRow] = []  # done today, shown struck-through below
        self.rest: list[TodoItem] = []  # open items in ## Rest
        self.has_rest = False
        self.rest_open = bool(settings.get("rest_open", False))
        # True while an inline field (Edit…) or the date picker (Pick date…) is open: rendering is deferred
        # so the 1 s poll can't destroy it, and item clicks are ignored.
        self.editing = False
        self._row_widgets: dict[tuple[str, str], tuple[tk.Frame, tk.Label]] = {}
        self._promoted: list[str] = []
        self.error: str | None = None
        self.last_sig = None
        self.loaded = False  # the file was read at least once (keep showing it while offline)
        self.offline = False
        self.worker = Worker()
        # Taskbar strip (Windows): replaces the tile. See the "taskbar strip" section.
        self.strip: tk.Toplevel | None = None
        self._bar: taskbar.Taskbar | None = None
        self._strip_hwnd = 0
        self._strip_hidden = False
        self._strip_ticks = 0
        self._strip_drag: dict | None = None
        self._card_moved = False  # dragged away from its place above the strip
        self._flash_saved: list[tuple[tk.Widget, str, str, str]] | None = None  # (widget, option, normal, flashed)
        self._last_daily: tuple[str, dt.date] | None = None  # latest daily tick, for Undo
        self.hidden_done: set[str] = self._load_hidden()  # done rows hidden today by "Clean done items"
        self.done_log: list[Completion] = self._load_done_log()  # completions made today
        self.minimized = bool(settings.get("minimized", False))
        self.busy = False
        self.status = ""
        self.status_is_error = False
        self._status_job: str | None = None
        self._poll_count = 0
        self._date = _today_iso()
        self._drag: dict | None = None
        self._reorder: dict | None = None  # item drag-and-drop state (see item_row)
        self._pending_rows: dict[str, list[tk.Frame]] = {}  # section -> open-item row frames, in order
        # True while the right-click menu is open. On Windows tk_popup() runs a modal loop
        # but after() timers keep firing; re-asserting -topmost then would raise the card
        # above its own menu, so the periodic topmost/placement refresh is paused.
        self._menu_open = False
        # Header animation state (see schedule_anim / play_anim).
        self.anim_canvas: tk.Canvas | None = None
        self.tile_anim_canvas: tk.Canvas | None = None
        self._anim_job: str | None = None
        self._anim_gen = 0
        self._anim_last: str | None = None
        self._anim_playing = False

        self.make_borderless()
        root.attributes("-topmost", True)
        try:
            if compat.IS_MAC:
                root.attributes("-transparent", True)
            else:
                root.attributes("-transparentcolor", TRANSPARENT)
        except tk.TclError:
            pass
        root.configure(bg=TRANSPARENT)
        for seq in compat.MENU_EVENTS:
            root.bind_all(seq, self.show_menu)
        root.protocol("WM_DELETE_WINDOW", self.exit)
        if compat.IS_MAC:
            root.createcommand("tk::mac::Quit", self.exit)  # Cmd-Q / Dock > Quit

        # Restore the saved position; ensure_on_screen() below validates it against the
        # monitors that exist *now* (e.g. a second monitor that has been unplugged).
        # Every monitor arrangement keeps its own position; a new one starts from the latest.
        mons = self.current_monitors()
        self._layout_key = monitors.layout_key(mons)
        start = self.saved_position(self._layout_key) or monitors.default_position(self.width, mons)
        if compat.IS_MAC:  # Aqua places a new window when idle, overwriting a position set before that
            root.update_idletasks()
        root.geometry(f"+{start[0]}+{start[1]}")

        self.outer: tk.Frame | None = None
        self.build()
        self.load()
        self.ensure_on_screen(full=True)
        if compat.IS_MAC:
            root.update_idletasks()  # the window must exist
            try:
                macos.show_everywhere()
            except (OSError, AttributeError, ValueError):
                pass  # the card still works, just with a Dock icon and on one Space
        root.after(POLL_MS, self.poll)
        root.after(FLASH_MS, self.flash)
        self.drain()
        self.strip_tick()

    # ------------------------------------------------------------------ helpers

    def make_borderless(self) -> None:
        """No title bar. On Tk 9 Aqua, overrideredirect leaves the title bar or, if the window
        is withdrawn first, a window that can't take keyboard focus; an empty style mask has
        neither problem. Tk 8.6 has no -stylemask."""
        if compat.IS_MAC:
            try:
                self.root.attributes("-stylemask", "")
                self.root.geometry("")  # or the window stops following its content's height
                return
            except tk.TclError:
                pass
        self.root.overrideredirect(True)

    def px(self, n: float) -> int:
        return int(round(n * self.s))

    def current_monitors(self) -> list[monitors.Monitor]:
        found = monitors.work_areas()
        if found:
            return found
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        return [monitors.Monitor(monitors.Rect(0, 0, sw, sh), primary=True)]

    def ensure_on_screen(self, full: bool) -> None:
        """Keep the window on an existing monitor.

        full=True: also nudge it fully inside its monitor (startup, minimize toggle).
        full=False: only rescue it if it can no longer be grabbed (periodic check,
        so a window the user parks half off-screen is left alone).
        """
        if self._drag or self._menu_open or (self.strip and self.minimized):
            return
        self.root.update_idletasks()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        mons = self.current_monitors()
        if not full and monitors.is_reachable(x, y, w, mons):
            return
        nx, ny = monitors.fit(x, y, w, h, mons)
        if (nx, ny) != (x, y):
            self.root.geometry(f"+{nx}+{ny}")
            self.root.update_idletasks()

    def saved_position(self, key: str) -> tuple[int, int] | None:
        """Where the user left the card on this monitor arrangement, else the latest position."""
        table = self.settings.get("positions")
        for pos in ((table or {}).get(key) if isinstance(table, dict) else None,
                    [self.settings.get("x"), self.settings.get("y")]):
            if isinstance(pos, list) and len(pos) == 2 and all(isinstance(v, int) for v in pos):
                return pos[0], pos[1]
        return None

    def remember_position(self) -> None:
        """Only called when the user placed the card, never for an automatic rescue: that way
        it returns to its spot when an unplugged monitor comes back."""
        if self.strip:
            return  # the card opens above the strip, not at its own position
        self.root.update_idletasks()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        key = monitors.layout_key(self.current_monitors())
        table = self.settings.get("positions")
        table = dict(table) if isinstance(table, dict) else {}
        table.pop(key, None)
        table[key] = [x, y]
        self.settings.update(x=x, y=y, positions=dict(list(table.items())[-12:]))

    def follow_monitors(self) -> None:
        """Monitors changed (dock, undock, resolution): go to this arrangement's position."""
        if self._drag or self._menu_open or self.editing:
            return
        key = monitors.layout_key(self.current_monitors())
        if key == self._layout_key:
            self.ensure_on_screen(full=False)
            return
        self._layout_key = key
        if self.strip:
            return  # strip_tick() follows the taskbar
        pos = self.saved_position(key)
        if pos:
            self.root.geometry(f"+{pos[0]}+{pos[1]}")
        self.ensure_on_screen(full=True)

    def font(self, size: int, bold: bool = False, overstrike: bool = False) -> tkfont.Font:
        families = set(tkfont.families(self.root))
        family = next((f for f in self.skin.fonts if f in families), "Courier New")
        return tkfont.Font(
            root=self.root,
            family=family,
            size=size,
            weight="bold" if bold else "normal",
            overstrike=overstrike,
        )

    def bind_menu(self, widget: tk.Widget) -> None:
        """Open the menu from this widget without also running its own click binding
        (control-click is a <Button-1> to anything not bound to it specifically)."""

        def context(e):
            self.show_menu(e)
            return "break"  # don't also run the global bind_all menu

        for seq in compat.MENU_EVENTS:
            widget.bind(seq, context)

    def fmt(self, template: str) -> str:
        return template.replace("{date}", _today_label()).replace("{stardate}", _stardate())

    # ------------------------------------------------------------------ build

    def build(self) -> None:
        """(Re)build every widget for the current skin."""
        self._flash_saved = None
        if self.outer is not None:
            self.outer.destroy()
        self._anim_gen += 1  # orphan any running animation of the old widgets
        self._anim_playing = False
        sk = self.skin
        self.f_title = self.font(10, bold=True)
        self.f_item = self.font(10)
        self.f_item_done = self.font(10, overstrike=True)
        self.f_small = self.font(8, bold=True)
        self.f_tiny = self.font(7)
        self.f_tiny_done = self.font(7, overstrike=True)
        mono = "Consolas" if "Consolas" in tkfont.families(self.root) else "Menlo"
        self.f_tag = tkfont.Font(root=self.root, family=mono, size=8, weight="bold")
        # Stamp text is rotated, which bitmap fonts (e.g. Fixedsys) cannot do: use TrueType.
        self.f_stamp = tkfont.Font(root=self.root, family=mono, size=14, weight="bold")

        self.outer = outer = tk.Frame(self.root, bg=TRANSPARENT)
        outer.pack()

        # --- expanded card -------------------------------------------------
        self.card = card = tk.Frame(
            outer, bg=sk.paper, highlightthickness=self.px(2), highlightbackground=sk.border, highlightcolor=sk.border
        )

        header = tk.Frame(card, bg=sk.paper, cursor="fleur")
        header.pack(fill="x", padx=self.px(12), pady=(self.px(10), self.px(4)))
        self.anim_canvas = None
        self.tile_anim_canvas = None
        if sk.mascot:
            animated = bool(ANIMATIONS.get(sk.mascot))
            m = self.mascot_canvas(header, sk.mascot, self.px(3), animated=animated)
            m.pack(side="left", padx=(0, self.px(6)))
            # Click = play an animation now (if the mascot has any); double-click = minimize.
            self.make_draggable(m, on_click=self.play_anim if animated else None, on_double=self.toggle_minimized)
            if animated:
                self.anim_canvas = m
                m.configure(cursor="hand2")
        self.title_lbl = tk.Label(
            header, text=self.fmt(sk.title), bg=sk.paper, fg=sk.accent, font=self.f_title, cursor="fleur"
        )
        self.title_lbl.pack(side="left", fill="x", expand=True)
        # Header: drag to move, double-click = same as the "–" button (minimize).
        self.make_draggable(header, on_double=self.toggle_minimized)
        self.make_draggable(self.title_lbl, on_double=self.toggle_minimized)

        self.dotted_rule(card)

        sec = tk.Frame(card, bg=sk.paper)
        sec.pack(fill="x", padx=self.px(12), pady=(self.px(8), self.px(4)))
        self.section_lbl = tk.Label(sec, text="", bg=sk.paper, fg=sk.accent, font=self.f_small, anchor="w")
        self.section_lbl.pack(side="left")
        self.sec_stamp = tk.Canvas(
            sec, width=self.px(90), height=self.px(22), bg=sk.paper, highlightthickness=0
        )
        self.sec_stamp.pack(side="left", padx=(self.px(8), 0))

        # Today's items live in a canvas so they can scroll; fit_items() sets its height.
        self.items_area = area = tk.Frame(card, bg=sk.paper)
        area.pack(fill="x", padx=(self.px(12), self.px(4)), pady=(0, self.px(6)))
        self.items_canvas = canvas = tk.Canvas(
            area, bg=sk.paper, highlightthickness=0, width=self.width - self.px(14), height=1,
            yscrollincrement=self.px(10),
        )
        canvas.pack(fill="x", padx=(0, self.px(8)))
        self.items_frame = tk.Frame(canvas, bg=sk.paper)
        win = canvas.create_window(0, 0, window=self.items_frame, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        self.items_frame.bind("<Configure>", lambda e: self.fit_items())
        thumb = tk.Frame(area, bg=sk.muted, width=self.px(3))

        def scrolled(first: str, last: str) -> None:
            if float(first) <= 0 and float(last) >= 1:
                thumb.place_forget()
            else:
                thumb.place(relx=1.0, rely=float(first), relheight=float(last) - float(first), anchor="ne")

        canvas.configure(yscrollcommand=scrolled)

        # Rest: heading toggle + (when open) a scrollable list. Filled by render().
        self.rest_frame = tk.Frame(card, bg=sk.paper)
        self.rest_frame.pack(fill="x", padx=self.px(12), pady=(0, self.px(4)))

        self.dotted_rule(card)

        add = tk.Frame(card, bg=sk.paper)
        add.pack(fill="x", padx=self.px(12), pady=(self.px(6), self.px(2)))
        plus = tk.Label(add, text="+", bg=sk.paper, fg=sk.accent, font=self.f_title, cursor="hand2")
        plus.pack(side="left", padx=(0, self.px(6)))
        self.entry = tk.Entry(
            add,
            bg=sk.paper,
            fg=sk.muted,
            insertbackground=sk.ink,
            relief="flat",
            highlightthickness=0,
            font=self.f_item,
        )
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.insert(0, PLACEHOLDER)
        self.entry.bind("<FocusIn>", self._entry_focus_in)
        self.entry.bind("<FocusOut>", self._entry_focus_out)
        self.entry.bind("<Button-1>", lambda e: self.entry.focus_force())
        self.entry.bind("<Return>", lambda e: self.add_from_entry())
        self.entry.bind("<Escape>", self._entry_escape)
        plus.bind("<Button-1>", lambda e: self.focus_entry())
        self.bind_menu(plus)

        self.status_lbl = tk.Label(card, text="", bg=sk.paper, fg=sk.muted, font=self.f_tiny, anchor="e")
        self.status_lbl.pack(fill="x", padx=(self.px(10), self.px(18)), pady=(0, self.px(4)))
        self.resize_grip(card)

        # --- minimized tile ------------------------------------------------
        self.tile = tk.Frame(
            outer, bg=sk.paper, highlightthickness=self.px(2), highlightbackground=sk.border, cursor="hand2"
        )
        if sk.mascot:
            # Same animations as the header (sprite only; the tile count stays). Animated:
            # the count is drawn on the mascot canvas so the tile stays compact and wide
            # frames (death ray, glide) pass over it.
            animated = self.anim_canvas is not None
            tm = self.mascot_canvas(self.tile, sk.mascot, self.px(2), animated=animated)
            tm.pack(side="left", padx=(self.px(4), self.px(4) if animated else 0), pady=0 if animated else self.px(4))
            self.make_draggable(tm, on_click=self.restore)
            if animated:
                self.tile_anim_canvas = tm
                sprite_h = len(MASCOTS[sk.mascot][0]) * self.px(2)
                h = max(sprite_h + 2 * self.px(4), self.f_title.metrics("linespace") + 2 * self.px(6))
                tm.configure(height=h)
                tm.sprite_dy = (h - sprite_h) // 2  # type: ignore[attr-defined]
                self.draw_sprite(tm, sk.mascot, MASCOTS[sk.mascot][0], self.px(2))
        self.tile_lbl: tk.Label | None = None
        if self.tile_anim_canvas is None:
            self.tile_lbl = tk.Label(self.tile, text="", bg=sk.paper, fg=sk.accent, font=self.f_title, cursor="hand2")
            self.tile_lbl.pack(side="left", padx=self.px(8), pady=self.px(6))
            self.make_draggable(self.tile_lbl, on_click=self.restore)
        self.make_draggable(self.tile, on_click=self.restore)

        # --- minimize / restore button (overhangs the top-right corner) ----
        self.min_btn = tk.Label(
            outer,
            text="–",
            bg=sk.button_bg,
            fg=sk.button_fg,
            font=self.f_title,
            width=2,
            cursor="hand2",
        )
        self.min_btn.bind("<Button-1>", lambda e: self.toggle_minimized())
        self.bind_menu(self.min_btn)

        self.rendered: tuple | None = None
        self.editing = False
        self.layout()
        if self.strip:
            self.fill_strip()
        self.render()
        self.set_status(self.status, self.status_is_error, sticky=True)
        self.schedule_anim()

    def layout(self) -> None:
        """Show either the card or the tile, keeping the top-right corner fixed."""
        self.root.update_idletasks()
        right = self.root.winfo_rootx() + self.root.winfo_width()
        top = self.root.winfo_rooty()
        had_size = self.root.winfo_width() > 1

        self.card.pack_forget()
        self.tile.pack_forget()
        target = self.tile if self.minimized and not self.strip else self.card
        target.pack(padx=(0, self.px(10)), pady=(self.px(8), 0))
        self.min_btn.configure(text="+" if target is self.tile else "–")
        self.min_btn.place(relx=1.0, x=0, y=self.px(14), anchor="ne")
        self.min_btn.lift()

        if had_size:
            self.root.update_idletasks()
            self.root.geometry(f"+{right - self.root.winfo_width()}+{top}")

    # ------------------------------------------------------------------ size

    def fit_items(self) -> None:
        """Height of the Today list: the user's, or what the items need, but never so tall
        that the card can't fit on its monitor. What doesn't fit scrolls."""
        canvas = self.items_canvas
        need = self.items_frame.winfo_reqheight()
        rest_of_card = self.card.winfo_reqheight() - canvas.winfo_reqheight() + self.px(8)
        room = self.monitor_area().height - rest_of_card
        height = max(self.px(MIN_LIST_H), min(self.list_h or need, room))
        if int(canvas.cget("height")) != height:
            canvas.configure(height=height)
        canvas.configure(scrollregion=(0, 0, 0, max(need, height)))

    def monitor_area(self) -> monitors.Rect:
        """Work area of the monitor the card is on."""
        x, y = self.root.winfo_x(), self.root.winfo_y()
        win = monitors.Rect(x, y, x + max(1, self.root.winfo_width()), y + max(1, self.root.winfo_height()))
        return max(self.current_monitors(), key=lambda m: win.intersection_area(m.work)).work

    def resize_grip(self, card: tk.Widget) -> None:
        """Bottom-right corner: drag to resize, double-click for the automatic size."""
        sk, n = self.skin, self.px(14)
        grip = tk.Canvas(card, width=n, height=n, bg=sk.paper, highlightthickness=0)
        try:
            grip.configure(cursor="bottom_right_corner" if compat.IS_MAC else "size_nw_se")
        except tk.TclError:
            pass
        for i in (3, 7, 11):
            d = self.px(i)
            grip.create_line(n - d, n - 1, n - 1, n - d, fill=sk.muted, width=max(1, self.px(1)))
        grip.place(relx=1.0, rely=1.0, anchor="se")

        def press(e):
            if self.editing or self.busy:
                return
            area = self.monitor_area()
            # _drag also pauses the monitor checks meanwhile
            self._drag = {
                "x": e.x_root, "y": e.y_root, "w": self.width, "h": int(self.items_canvas.cget("height")),
                "max_w": area.width - self.px(40), "size": None,
            }

        def motion(e):
            st = self._drag
            if not st or "max_w" not in st:
                return
            dx, dy = e.x_root - st["x"], e.y_root - st["y"]
            if st["size"] is None and abs(dx) + abs(dy) <= 3:
                return
            width = max(self.px(MIN_WIDTH), min(st["w"] + dx, st["max_w"]))
            # Dragging sideways only keeps the automatic height.
            list_h = max(self.px(MIN_LIST_H), st["h"] + dy) if abs(dy) > self.px(8) or st["size"] and st["size"][1] else None
            st["size"] = (width, list_h)
            # Cheap preview; the text is wrapped again on release.
            if list_h:
                self.list_h = list_h
                self.fit_items()
            for c in card.winfo_children():
                if isinstance(c, tk.Canvas) and c is not grip:  # the separator lines set the card's width
                    c.configure(width=width)
            self.items_canvas.configure(width=width - self.px(14))
            for c in self.rest_frame.winfo_children():
                if isinstance(c, tk.Canvas):
                    c.configure(width=width - self.px(14))

        def release(e):
            st, self._drag = self._drag, None
            if st and st.get("size"):
                self.set_size(st["size"][0], st["size"][1] or self.list_h)

        grip.bind("<ButtonPress-1>", press)
        grip.bind("<B1-Motion>", motion)
        grip.bind("<ButtonRelease-1>", release)
        grip.bind("<Double-Button-1>", lambda e: self.reset_size())
        self.bind_menu(grip)

    def set_size(self, width: int, list_h: int | None) -> None:
        self.width, self.list_h = width, list_h
        self.settings["width"] = round(width / self.s)
        self.settings["list_h"] = round(list_h / self.s) if list_h else None
        typed = "" if self.entry.cget("fg") == self.skin.muted else self.entry.get()
        self.build()
        if typed:
            self._entry_focus_in()
            self.entry.insert(0, typed)
        self.ensure_on_screen(full=True)
        self.anchor_card()
        self.remember_position()
        self.save_settings()

    def reset_size(self) -> None:
        if not self.editing and not self.busy:
            self.set_size(self.px(DEFAULT_WIDTH), None)

    def dotted_rule(self, parent: tk.Widget) -> None:
        sk = self.skin
        if sk.rule == "lcars":
            self.lcars_rule(parent)
            return
        if sk.rule == "teeth":
            self.teeth_rule(parent)
            return
        if sk.rule == "paws":
            self.paws_rule(parent)
            return
        h = self.px(3)
        c = tk.Canvas(parent, width=self.width, height=h, bg=self.skin.paper, highlightthickness=0)
        c.pack(fill="x", padx=self.px(10))
        step, dot = self.px(5), self.px(2)
        for x in range(0, self.width, step):
            c.create_rectangle(x, 0, x + dot, dot, fill=self.skin.accent, outline="")

    def teeth_rule(self, parent: tk.Widget) -> None:
        """Domo-kun's mouth: red band with white teeth top and bottom."""
        sk, h, t = self.skin, self.px(10), self.px(10)
        c = tk.Canvas(parent, width=self.width, height=h, bg=sk.paper, highlightthickness=0)
        c.pack(fill="x", padx=self.px(10), pady=self.px(2))
        c.create_rectangle(0, 0, self.width, h, fill=sk.accent, outline="")
        for x in range(0, self.width, t):
            c.create_polygon(x, 0, x + t, 0, x + t / 2, h * 0.5, fill="#ffffff", outline="")
            c.create_polygon(x + t / 2, h, x + t * 1.5, h, x + t, h * 0.5, fill="#ffffff", outline="")

    def paws_rule(self, parent: tk.Widget) -> None:
        """A trail of little paw prints."""
        sk, h, step = self.skin, self.px(10), self.px(24)
        c = tk.Canvas(parent, width=self.width, height=h + self.px(2), bg=sk.paper, highlightthickness=0)
        c.pack(fill="x", padx=self.px(10))
        for i, x in enumerate(range(self.px(4), self.width - self.px(10), step)):
            dy = self.px(2) if i % 2 else 0  # alternate like footsteps
            self.draw_paw(c, x, dy, self.px(10), sk.muted)

    def draw_paw(self, c: tk.Canvas, x: float, y: float, size: float, color: str) -> None:
        """Paw print fitting in a size x size box at (x, y)."""
        s = size / 10
        c.create_oval(x + 2.5 * s, y + 4.5 * s, x + 7.5 * s, y + 9.5 * s, fill=color, outline="")  # pad
        for tx, ty in ((0.5, 3.0), (2.8, 0.5), (5.2, 0.5), (7.5, 3.0)):  # toes
            c.create_oval(x + tx * s, y + ty * s, x + (tx + 2.2) * s, y + (ty + 2.6) * s, fill=color, outline="")

    def lcars_rule(self, parent: tk.Widget) -> None:
        """Segmented LCARS bar: coloured blocks with gaps, rounded outer ends."""
        sk, h, gap = self.skin, self.px(8), self.px(3)
        c = tk.Canvas(parent, width=self.width, height=h, bg=sk.paper, highlightthickness=0)
        c.pack(fill="x", padx=self.px(10), pady=self.px(2))
        widths = (0.32, 0.08, 0.22, 0.05, 0.18, 0.15)  # fractions of the bar
        colors = sk.rule_colors or (sk.accent,)
        x = 0.0
        for i, frac in enumerate(widths):
            w = self.width * frac - gap
            color = colors[i % len(colors)]
            x0, x1 = x, x + w
            if i == 0:  # rounded left cap
                c.create_oval(x0, 0, x0 + h, h, fill=color, outline="")
                x0 += h / 2
            if i == len(widths) - 1:  # rounded right cap
                x1 = self.width
                c.create_oval(x1 - h, 0, x1, h, fill=color, outline="")
                x1 -= h / 2
            c.create_rectangle(x0, 0, x1, h, fill=color, outline="")
            x += w + gap

    def mascot_canvas(self, parent: tk.Widget, key: str, p: int, animated: bool = False) -> tk.Canvas:
        """Pixel-art mascot. ``animated``: sized to fit the widest animation frame too."""
        rows, _palette = MASCOTS[key]
        sprites = [rows] + ([f.rows for a in ANIMATIONS.get(key, ()) for f in a.frames] if animated else [])
        w = max(len(r) for s in sprites for r in s) * p
        h = max(len(s) for s in sprites) * p
        c = tk.Canvas(parent, width=w, height=h, bg=self.skin.paper, highlightthickness=0, cursor="fleur")
        self.draw_sprite(c, key, rows, p)
        return c

    def draw_sprite(self, c: tk.Canvas, key: str, rows, p: int) -> None:
        """(Re)draw the sprite (canvas items tagged "sprite"), on top of any other items
        such as the tile's count, so e.g. a death ray passes over it. ``c.sprite_dy``
        (optional) shifts it down."""
        palette = MASCOTS[key][1]
        dy = getattr(c, "sprite_dy", 0)
        c.delete("sprite")
        for y, row in enumerate(rows):
            for x, ch in enumerate(row):
                if ch in palette:
                    c.create_rectangle(
                        x * p, dy + y * p, (x + 1) * p, dy + (y + 1) * p, fill=palette[ch], outline="", tags="sprite"
                    )

    def set_tile_text(self, text: str) -> None:
        """Minimized tile count. Animated skins draw it on the mascot canvas (compact tile;
        wide frames draw over it), sized to the base sprite + text like the plain label."""
        if self.tile_lbl is not None:
            self.tile_lbl.configure(text=text)
            return
        c, sk = self.tile_anim_canvas, self.skin
        assert c is not None and sk.mascot
        p, gap = self.px(2), self.px(8)
        base_w = max(len(r) for r in MASCOTS[sk.mascot][0]) * p
        anim_w = max(len(r) for a in ANIMATIONS[sk.mascot] for f in a.frames for r in f.rows) * p
        c.delete("count")
        c.create_text(
            base_w + gap, int(c.cget("height")) // 2, text=text, anchor="w", fill=sk.accent, font=self.f_title, tags="count"
        )
        c.tag_lower("count")
        c.configure(width=max(anim_w, base_w + gap + self.f_title.measure(text) + gap))

    # ------------------------------------------------------------------ header animation
    #
    # Optional per skin (skins.ANIMATIONS[mascot]). After a random idle pause
    # (skin.anim_idle seconds) a random animation (weighted, never the same twice in a
    # row when there is a choice) plays a random number of times. Clicking the mascot
    # plays one right away. Nothing runs while minimized. build() bumps _anim_gen so
    # callbacks belonging to destroyed widgets (skin change) die quietly.

    def schedule_anim(self) -> None:
        if self._anim_job:
            self.root.after_cancel(self._anim_job)
            self._anim_job = None
        if self.anim_canvas is None:
            return
        lo, hi = self.skin.anim_idle
        self._anim_job = self.root.after(int(random.uniform(lo, hi) * 1000), self.play_anim)

    def play_anim(self) -> None:
        self._anim_job = None
        if self.anim_canvas is None or self._anim_playing:
            return
        # Play on whichever mascot is visible: header (card) or tile (minimized, no title).
        if self.minimized and self.tile_anim_canvas is not None:
            target = (self.tile_anim_canvas, self.px(2), False)
        else:
            target = (self.anim_canvas, self.px(3), True)
        anims = ANIMATIONS.get(self.skin.mascot or "", ())
        choices = [a for a in anims if a.name != self._anim_last] or list(anims)
        anim = random.choices(choices, weights=[a.weight for a in choices])[0]
        self._anim_last = anim.name
        frames = list(anim.frames) * random.randint(*anim.repeat)
        self._anim_playing = True
        self._anim_step(self._anim_gen, target, frames, 0)

    def _anim_step(self, gen: int, target: tuple, frames: list[Frame], i: int) -> None:
        """``target`` = (canvas, pixel size, whether to animate the header title)."""
        if gen != self._anim_gen:
            return  # widgets were rebuilt
        c, p, titled = target
        sk = self.skin
        assert sk.mascot
        if i >= len(frames):
            self.draw_sprite(c, sk.mascot, MASCOTS[sk.mascot][0], p)
            if titled:
                self.title_lbl.configure(text=self.fmt(sk.title))
            self._anim_playing = False
            self.schedule_anim()
            return
        f = frames[i]
        self.draw_sprite(c, sk.mascot, f.rows, p)
        if titled:
            self.title_lbl.configure(text=self.fmt(f.title) if f.title else self.fmt(sk.title))
        self.root.after(f.ms, lambda: self._anim_step(gen, target, frames, i + 1))

    def make_draggable(
        self,
        widget: tk.Widget,
        on_click: Callable[[], None] | None = None,
        on_double: Callable[[], None] | None = None,
    ) -> None:
        def press(e):
            self._drag = {"x": e.x_root, "y": e.y_root, "wx": self.root.winfo_x(), "wy": self.root.winfo_y(), "moved": False}

        def motion(e):
            if not self._drag:
                return
            dx, dy = e.x_root - self._drag["x"], e.y_root - self._drag["y"]
            if abs(dx) + abs(dy) > 3:
                self._drag["moved"] = True
            if self._drag["moved"]:
                self.root.geometry(f"+{self._drag['wx'] + dx}+{self._drag['wy'] + dy}")

        def release(e):
            drag, self._drag = self._drag, None
            if drag is None:  # the press opened the menu instead (control-click)
                return
            if drag["moved"]:
                self._card_moved = True
                self.remember_position()
                self.save_settings()
            elif on_click:
                on_click()

        widget.bind("<ButtonPress-1>", press)
        widget.bind("<B1-Motion>", motion)
        widget.bind("<ButtonRelease-1>", release)
        self.bind_menu(widget)
        if on_double:
            widget.bind("<Double-Button-1>", lambda e: on_double())

    # ------------------------------------------------------------------ render

    def render(self) -> None:
        if self.editing or self._reorder:
            return
        key = (
            tuple(self.items), tuple(self.done_rows), tuple(self.rest), self.has_rest, self.rest_open,
            self.error, self._date, self._timed_state(),
        )
        if key == self.rendered:
            return
        self.rendered = key
        self.render_strip()
        sk = self.skin
        self._row_widgets = {}
        self._pending_rows = {}
        for w in self.items_frame.winfo_children():
            w.destroy()
        for w in self.rest_frame.winfo_children():
            w.destroy()
        if not self._anim_playing:
            self.title_lbl.configure(text=self.fmt(sk.title))

        today_done = [r for r in self.done_rows if r.item.section != REST]
        now = dt.datetime.now()
        upcoming = [i for i in self.items if i.timed and i.timed.upcoming(now)]
        n, d = len(self.items) - len(upcoming), len(today_done)
        self.section_lbl.configure(
            text=f"{self.fmt(sk.section)}  ({d}/{n + d})" if not self.error else "⚠ PROBLEM"
        )
        self.set_tile_text("!" if self.error else (str(n) if n else "✓"))
        self.sec_stamp.delete("all")
        if not self.error and not n and d:  # everything for today is done: "DONE!" tag
            self.draw_stamp(self.sec_stamp, self.px(45), self.px(11), sk.stamp, self.f_tag, 6)

        if self.error:
            tk.Label(
                self.items_frame,
                text=self.error,
                bg=sk.paper,
                fg=sk.accent,
                font=self.f_item,
                wraplength=self.width - self.px(30),
                justify="left",
                anchor="w",
            ).pack(fill="x", pady=self.px(4))
            return
        if not self.items and not today_done:
            self.stamp(self.items_frame)
        for item in self.items:
            self.item_row(self.items_frame, item)
        for row in today_done:
            self.item_row(self.items_frame, row.item, done_row=row)
        self.bind_wheel(self.items_canvas, [self.items_canvas, *_descendants(self.items_frame)])
        self.render_rest()
        self.root.update_idletasks()
        self.fit_items()
        height, before = int(self.items_canvas.cget("height")), self._list_height
        self._list_height = height
        if before is not None and height > before and not self.minimized:
            self.ensure_on_screen(full=True)  # the list grew: don't run off the bottom
        if not self._card_moved:
            self.anchor_card()

    def render_rest(self) -> None:
        """``REST (n) ▸`` toggle and, when open, the Rest items in a scroll area."""
        if not self.has_rest:
            return
        sk = self.skin
        rest_done = [r for r in self.done_rows if r.item.section == REST]  # completed from Rest today
        toggle = tk.Label(
            self.rest_frame, text=f"REST ({len(self.rest)}) {'▾' if self.rest_open else '▸'}",
            bg=sk.paper, fg=sk.muted, font=self.f_small, anchor="w", cursor="hand2",
        )
        toggle.pack(fill="x", pady=(self.px(2), self.px(2)))
        toggle.bind("<Button-1>", lambda e: self.toggle_rest())
        self.bind_menu(toggle)
        toggle.bind("<Enter>", lambda e: toggle.configure(fg=sk.accent))
        toggle.bind("<Leave>", lambda e: toggle.configure(fg=sk.muted))
        if not self.rest_open or not (self.rest or rest_done):
            return
        canvas = tk.Canvas(
            self.rest_frame, bg=sk.paper, highlightthickness=0, width=self.width - self.px(14), height=1,
            yscrollincrement=self.px(10),
        )
        canvas.pack(fill="x")
        inner = tk.Frame(canvas, bg=sk.paper)
        win = canvas.create_window(0, 0, window=inner, anchor="nw")
        widgets: list[tk.Widget] = [canvas, inner]
        for item in self.rest:
            widgets += self.item_row(inner, item)
        for row in rest_done:
            widgets += self.item_row(inner, row.item, done_row=row)
        inner.update_idletasks()
        h = inner.winfo_reqheight()
        canvas.configure(height=min(h, self.px(REST_MAX_H)), scrollregion=(0, 0, 0, h))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        self.bind_wheel(canvas, widgets)

    def bind_wheel(self, canvas: tk.Canvas, widgets: list[tk.Widget]) -> None:
        """Scroll ``canvas`` with the wheel / trackpad over ``widgets``, if anything is cut off."""

        def scroll(units: int) -> None:
            if canvas.yview() != (0.0, 1.0):
                canvas.yview_scroll(units, "units")

        def wheel(e):
            scroll(compat.wheel_units(e.delta))
            return "break"

        leftover = [0.0]  # trackpad pixels not yet worth a whole scroll unit

        def touchpad(e):  # Tk 9 reports trackpads separately, in pixels
            dy = float(self.root.tk.splitlist(self.root.tk.call("tk::PreciseScrollDeltas", e.delta))[1])
            step = self.px(10)
            units = int((leftover[0] + dy) / step)
            leftover[0] += dy - units * step
            if units:
                scroll(-units)
            return "break"

        for w in widgets:
            w.bind("<MouseWheel>", wheel)
            if compat.IS_MAC:
                try:
                    w.bind("<TouchpadScroll>", touchpad)
                except tk.TclError:  # Tk 8.6 has no such event; flicks arrive as <MouseWheel>
                    pass

    def item_row(self, parent: tk.Widget, item: TodoItem, done_row: DoneRow | None = None) -> list[tk.Widget]:
        """A pending item (click = complete) or, with ``done_row``, a done one (click = undo).
        Returns the row's widgets."""
        sk = self.skin
        rest = item.section == REST
        row = tk.Frame(parent, bg=sk.paper, cursor="hand2")
        row.pack(fill="x", pady=self.px(3))
        size = self.px(14)
        box = tk.Canvas(row, width=size, height=size, bg=sk.paper, highlightthickness=0, cursor="hand2")
        box.pack(side="left", anchor="n", pady=(self.px(2), 0), padx=(0, self.px(8)))
        done = done_row is not None
        self.draw_box(box, size, checked=done)
        wrap = self.width - self.px(52)
        extra: list[tk.Widget] = []
        upcoming = False
        if item.timed is not None:
            now = dt.datetime.now()
            due, late = item.timed.due or now.date(), item.timed.overdue(now) and not done
            upcoming = item.timed.upcoming(now) and not done
            text = f"{'LATE ' if late else 'by '}{model.short_time(item.timed.time)}"
            if not done and due != now.date():
                text = f"{_short_date(due)} {text}"
            badge = tk.Label(
                row, text=text, bg=sk.paper, fg=sk.muted if done or upcoming else sk.accent,
                font=self.f_small if late else self.f_tiny, cursor="hand2",
            )
            badge.pack(side="right", anchor="n", pady=(self.px(2), 0), padx=(self.px(4), 0))
            wrap -= badge.winfo_reqwidth() + self.px(6)
            extra.append(badge)
        if item.scheduled is not None:
            badge = tk.Label(
                row, text=f"\u23f3 {_short_date(item.scheduled)}", bg=sk.paper, fg=sk.accent,
                font=self.f_tiny, cursor="hand2",
            )
            badge.pack(side="right", anchor="n", pady=(self.px(2), 0), padx=(self.px(4), 0))
            wrap -= self.px(60)
            extra.append(badge)
        body = tk.Frame(row, bg=sk.paper, cursor="hand2")
        body.pack(side="left", fill="x", expand=True)
        base_fg = sk.muted if done or rest or upcoming else sk.ink
        lbl = tk.Label(
            body, text=item.timed.label if item.timed else item.text, bg=sk.paper, fg=base_fg, font=self.f_item_done if done else self.f_item,
            wraplength=wrap, justify="left", anchor="w", cursor="hand2",
        )
        lbl.pack(fill="x")
        if not done:
            self._row_widgets.setdefault((item.section, item.text), (body, lbl))
            if item.timed is None:  # timed items are sorted by deadline, not by hand
                self._pending_rows.setdefault(item.section, []).append(row)
        widgets = [row, box, body, lbl, *extra]
        for child in item.children:
            m = model.ITEM_RE.match(child)
            text = (m.group("text") or "") if m else child.strip().lstrip("-*+ ")
            child_done = bool(m and m.group("mark") in "xX")
            c = tk.Label(
                body, text=f"↳ {text}", bg=sk.paper, fg=sk.muted,
                font=self.f_tiny_done if child_done else self.f_tiny,
                wraplength=wrap, justify="left", anchor="w", cursor="hand2",
            )
            c.pack(fill="x")
            widgets.append(c)

        def enter(_):
            if not self.busy:
                lbl.configure(fg=sk.accent)

        def leave(_):
            lbl.configure(fg=base_fg)

        def context(e):
            self.show_menu(e, item=None if done else item, done_row=done_row)
            return "break"  # don't also run the global bind_all menu

        for w in widgets:
            if done_row is not None:
                w.bind("<Button-1>", lambda e, r=done_row: self.on_done_click(r))
            else:  # click = complete; press-and-drag = reorder
                w.bind("<ButtonPress-1>", lambda e, it=item: self.reorder_press(e, it))
                w.bind("<B1-Motion>", self.reorder_motion)
                w.bind("<ButtonRelease-1>", lambda e, it=item, b=box, l=lbl: self.reorder_release(e, it, b, l))
            w.bind("<Enter>", enter)
            w.bind("<Leave>", leave)
            for seq in compat.MENU_EVENTS:
                w.bind(seq, context)
        return widgets

    def draw_box(self, c: tk.Canvas, size: int, checked: bool) -> None:
        c.delete("all")
        sk, w, pad = self.skin, self.px(2), self.px(1)
        shape = c.create_oval if sk.check_shape == "circle" else c.create_rectangle
        if sk.check_shape == "paw":
            shape(pad, pad, size - pad, size - pad, outline=sk.check, width=w)
            if checked:
                inner = size - 4 * pad
                self.draw_paw(c, 2 * pad, 2 * pad, inner, sk.accent)
            return
        if checked:
            shape(pad, pad, size - pad, size - pad, outline=sk.check, width=w, fill=sk.accent)
        else:
            shape(pad, pad, size - pad, size - pad, outline=sk.check, width=w)

    def stamp(self, parent: tk.Widget) -> None:
        sk = self.skin
        h = self.px(70)
        c = tk.Canvas(parent, width=self.width - self.px(30), height=h, bg=sk.paper, highlightthickness=0)
        c.pack(fill="x")
        cx = (self.width - self.px(30)) / 2
        self.draw_stamp(c, cx, h / 2 - self.px(6), sk.stamp, self.f_stamp, 8)
        c.create_text(cx, h - self.px(8), text=sk.empty, fill=sk.muted, font=self.f_tiny)

    def draw_stamp(self, c: tk.Canvas, cx: float, cy: float, text: str, font: tkfont.Font, angle: float) -> None:
        """Rotated rubber-stamp text with a rotated frame around it."""
        sk = self.skin
        c.create_text(cx, cy, text=text, angle=angle, fill=sk.accent, font=font)
        hw = font.measure(text) / 2 + self.px(5)
        hh = font.metrics("linespace") / 2 + self.px(1)
        t = math.radians(angle)
        pts = []
        for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)):
            pts += [cx + dx * math.cos(t) + dy * math.sin(t), cy - dx * math.sin(t) + dy * math.cos(t)]
        c.create_polygon(pts, outline=sk.accent, fill="", width=self.px(2))

    # ------------------------------------------------------------------ status

    def set_status(self, text: str, error: bool = False, sticky: bool = False) -> None:
        self.status, self.status_is_error = text, error
        if not hasattr(self, "status_lbl"):
            return
        self.status_lbl.configure(text=text, fg=self.skin.accent if error else self.skin.muted)
        if self._status_job:
            self.root.after_cancel(self._status_job)
            self._status_job = None
        if not sticky and not error:
            self._status_job = self.root.after(3000, self.idle_status)

    def idle_status(self) -> None:
        self.set_status(f"synced {dt.datetime.now():%H:%M} · {self.file.path.name}", sticky=True)

    # ------------------------------------------------------------------ data

    # All file access runs on self.worker; results come back through drain() on the Tk thread.

    def drain(self) -> None:
        self.worker.drain()
        if self.worker.waiting() > OFFLINE_AFTER:
            self.set_offline()
        self.root.after(40, self.drain)

    def set_offline(self) -> None:
        """The disk / NAS doesn't answer: keep the last known list (and keep flashing)."""
        if not self.offline:
            self.offline = True
            self.set_status("offline · can't reach the file, retrying", error=True)
        if not self.loaded:
            self.error = f"Can't reach the file yet, retrying:\n{self.file.path}"
            self.render()

    def set_online(self) -> None:
        if self.offline:
            self.offline = False
            self.idle_status()

    def load(self, quiet: bool = False) -> None:
        file = self.file

        def done(snap: Snapshot | None, error: BaseException | None) -> None:
            if file is not self.file:
                return  # another file was chosen meanwhile
            if error is not None:
                self.read_failed(error)
                return
            self.set_online()
            self.apply(snap)
            if not quiet:
                self.idle_status()
            now = dt.datetime.now()
            if not self.busy and (
                model.due_items(snap.text, now.date()) or model.settle_timed(snap.text, now) != snap.text
            ):
                self.edit(lambda text: text)  # edit() promotes due Rest items and tidies timed ones

        self.worker.submit(file.read, done)

    def read_failed(self, error: BaseException) -> None:
        self.last_sig = None
        if isinstance(error, _Missing):  # the folder is there, the file is not
            self.set_online()
            self.loaded = False
            self.items, self.done_rows, self.rest = [], [], []
            self.error = f"File not found:\n{self.file.path}"
            self.render()
        elif isinstance(error, OSError):
            self.set_offline()
        else:
            self.set_status(f"read failed: {error}", error=True)

    def apply(self, snap: Snapshot) -> None:
        self.last_sig = snap.signature
        self.loaded = True
        now = dt.datetime.now()
        try:
            today = model.today_items(snap.text)
            finished = [i for i in today if i.done or (i.timed and i.timed.done_today(now))]
            pending = [i for i in today if i not in finished]
            # Overdue and next deadlines first, then the rest in file order.
            timed = [i for i in pending if i.timed]
            timed.sort(key=lambda i: (i.timed.due or now.date(), i.timed.time))
            later = [i for i in timed if i.timed.upcoming(now)]
            self.items = [i for i in timed if i not in later] + [i for i in pending if not i.timed] + later
            self.error = None
            # Done today = what we moved to Done today (still there), what other devices moved
            # there today, and items ticked in place in Today.
            log = [c for c in self.done_log if model.completion_in_done(snap.text, c)]
            ours = {c.done_block for c in log}
            log += [c for c in model.done_on(snap.text, now.date()) if c.done_block not in ours]
            self.done_rows = [
                DoneRow(
                    TodoItem(c.text, True, c.done_block[1:], section=c.section, timed=model.parse_timed(c.text)), c
                )
                for c in log if c.text not in self.hidden_done
            ] + [DoneRow(i, None) for i in finished if i.text not in self.hidden_done]
            self.rest = model.rest_items(snap.text)
            self.has_rest = model.has_section(snap.text, REST)
        except TodoError as e:
            self.items, self.done_rows, self.rest, self.error = [], [], [], str(e)
        self.render()

    def poll(self) -> None:
        try:
            self._poll_count += 1
            if self._poll_count % TOPMOST_EVERY == 0 and not self._menu_open:
                self.root.attributes("-topmost", True)
                self.follow_monitors()  # monitor unplugged / came back / resolution changed
            if _today_iso() != self._date:  # new day: yesterday's done items stop showing
                self._date = _today_iso()
                self.done_log = []
                self.hidden_done.clear()
                self._last_daily = None
                self.save_settings()
                self.last_sig = None
            self.render()  # a deadline may have passed
            if not self.busy and not self.worker.pending:
                file = self.file
                self.worker.submit(lambda: _check(file), lambda sig, err: self.polled(file, sig, err))
        finally:
            self.root.after(POLL_MS, self.poll)

    def polled(self, file: TodoFile, sig, error: BaseException | None) -> None:
        if file is not self.file:
            return
        if error is not None:
            self.read_failed(error)
        elif sig != self.last_sig:
            self.load()
        else:
            self.set_online()

    def edit(
        self,
        fn: Callable[[str], str],
        ok: str | Callable[[], str] | None = None,
        commit: Callable[[], None] | None = None,
        failed: Callable[[], None] | None = None,
    ) -> None:
        """Apply ``fn`` to the freshest file text and write it, in the background.

        ``fn`` runs on the worker thread, possibly more than once: no Tk, no side effects
        beyond overwriting its own result. Once saved, ``commit`` runs (before the list is
        redrawn) and ``ok`` is shown; otherwise ``failed`` runs and the error is shown.

        Every write also moves due scheduled Rest items to Today, tidies timed items and,
        if anything changed, sets the frontmatter ``updated:`` date."""
        promoted: list[str] = []
        file = self.file

        def full(text: str) -> str:
            now = dt.datetime.now()
            new, moved = model.promote_due(fn(text), now.date())
            new = model.settle_timed(new, now)
            promoted[:] = moved
            return text if new == text else model.touch_updated(new, now.date().isoformat())

        def done(snap: Snapshot | None, error: BaseException | None) -> None:
            if file is not self.file:
                self.busy = False
                return
            if error is None:
                self.offline = False
                if commit:
                    commit()
                    self.save_settings()
                self.apply(snap)
                message = ok() if callable(ok) else ok
                if promoted:
                    message = f"\u23f3 now for today: {_clip(', '.join(promoted), 40)}"
                if message:
                    self.set_status(message)
                return
            if failed:
                failed()
            self.rendered = None  # undo any optimistic drawing
            self.render()
            self.load(quiet=True)
            if isinstance(error, FileNotFoundError):
                message = "not saved: can't reach the file"
            elif isinstance(error, OSError):
                message = f"not saved: {error.strerror or error}"
            else:
                message = str(error) if isinstance(error, TodoError) else f"not saved: {error}"
            self.set_status(message, error=True)

        self.worker.submit(lambda: file.update(full), done)

    # ------------------------------------------------------------------ taskbar strip
    #
    # A small window over an empty part of a taskbar: next item, how many more, flashing. It
    # replaces the tile, so "minimized" then means that the card itself is withdrawn.
    # settings["taskbar"] is the monitor; while that taskbar doesn't exist (undocked, Explorer
    # restarting) the normal tile / card is used.

    def display_mode(self) -> str:
        """``card``, ``tile`` or the key of the monitor whose taskbar holds the strip
        (plus ``COMPACT``)."""
        if self.strip:
            return self._bar.key + (COMPACT if self.settings.get("strip_compact") else "")
        return "tile" if self.minimized else "card"

    def set_display(self, mode: str) -> None:
        """*Display as* menu; remembered on this computer."""
        if mode in ("card", "tile"):
            self.settings["taskbar"] = None
            if self.strip:
                self.minimized = mode == "tile"
                self.close_strip()
            elif self.minimized != (mode == "tile"):
                self.toggle_minimized()
        elif self.strip and mode.removesuffix(COMPACT) == self._bar.key:  # only the width changes
            self.settings["strip_compact"] = mode.endswith(COMPACT)
            self.place_strip()
            self.render_strip()
        else:
            self.settings["strip_compact"] = mode.endswith(COMPACT)
            mode = mode.removesuffix(COMPACT)
            if self.settings.get("strip_bar") not in (None, mode):
                self.settings.pop("strip_gap", None)  # another taskbar: back to the default spot
            self.settings["taskbar"] = self.settings["strip_bar"] = mode
            self.close_strip()
            self.minimized = True
            self.find_strip_bar()
        self.save_settings()

    def find_strip_bar(self) -> None:
        key = self.settings.get("taskbar")
        bar = next((b for b in taskbar.find() if b.key == key), None) if key else None
        if bar and self.strip is None:
            self.open_strip(bar)
        elif bar:
            self._bar = bar
            self.place_strip()
        elif self.strip:
            self.close_strip()

    def open_strip(self, bar: taskbar.Taskbar) -> None:
        self._bar = bar
        self.strip = strip = tk.Toplevel(self.root, bg=self.skin.paper)
        strip.overrideredirect(True)
        strip.attributes("-topmost", True)
        self.place_strip()
        self.fill_strip()
        self.render_strip()
        strip.update_idletasks()
        self._strip_hwnd, self._strip_hidden = taskbar.prepare(strip.winfo_id()), False
        self.show_card()

    def close_strip(self) -> None:
        if self.strip is None:
            return
        self.strip.destroy()
        self.strip = self._bar = None
        self.layout()
        self.root.deiconify()
        pos = self.saved_position(self._layout_key)
        if pos:
            self.root.geometry(f"+{pos[0]}+{pos[1]}")
        self.ensure_on_screen(full=True)

    def show_card(self) -> None:
        """Strip mode: hide the card, or open it above the strip."""
        if self.minimized:
            self.root.withdraw()
            return
        self._card_moved = False
        self.layout()
        self.fit_items()
        self.anchor_card()  # before it shows, so it doesn't flash up at its old place...
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.anchor_card()  # ...and after: re-creating the window can restore the old position

    def anchor_card(self) -> None:
        if not self.strip or self.minimized or self._drag:
            return
        self.root.update_idletasks()
        r = self.strip_place()
        x, y = r.right - self.root.winfo_reqwidth(), self._bar.rect.top - self.root.winfo_reqheight() - self.px(6)
        self.root.geometry(f"+{max(self._bar.monitor.left, x)}+{max(self._bar.monitor.top, y)}")
        self.root.update_idletasks()

    def strip_place(self) -> monitors.Rect:
        bar = self._bar
        gap, width = self.settings.get("strip_gap"), self.settings.get("strip_width")
        width = width if isinstance(width, int) else STRIP_WIDTH
        if self.settings.get("strip_compact"):  # half the normal strip, unless it was resized itself
            own = self.settings.get("strip_width_compact")
            width = own if isinstance(own, int) else width // 2
        if isinstance(gap, int):
            gap = self.px(gap)
        else:
            gap = bar.rect.right - bar.tray_left + self.px(6) if bar.tray_left else self.px(STRIP_GAP)
        return taskbar.strip_rect(bar.rect, gap, self.px(width), self.px(4))

    def place_strip(self) -> None:
        r = self.strip_place()
        self.strip.geometry(f"{r.width}x{r.height}+{r.left}+{r.top}")

    def fill_strip(self) -> None:
        """(Re)create the strip's widgets for the current skin."""
        for w in self.strip.winfo_children():
            w.destroy()
        sk = self.skin
        self.strip.configure(bg=sk.paper)
        body = tk.Frame(self.strip, bg=sk.paper, highlightthickness=1, highlightbackground=sk.border)
        body.pack(fill="both", expand=True)
        body.pack_propagate(False)
        edge = tk.Frame(body, bg=sk.paper, width=self.px(6), cursor="sb_h_double_arrow")
        edge.pack(side="left", fill="y")
        size = self.px(14)
        self.strip_box = tk.Canvas(body, width=size, height=size, bg=sk.paper, highlightthickness=0, cursor="hand2")
        self.strip_box.pack(side="left", padx=(self.px(4), self.px(8)))
        self.strip_more = tk.Label(body, bg=sk.paper, fg=sk.muted, font=self.f_small, cursor="hand2")
        self.strip_more.pack(side="right", padx=(0, self.px(6)))
        self.strip_text = tk.Label(body, bg=sk.paper, cursor="hand2")
        self.strip_text.pack(side="left")
        self.strip_time = tk.Label(body, bg=sk.paper, font=self.f_small, cursor="hand2")
        self.strip_time.pack(side="left", padx=self.px(4))
        self.strip_next = tk.Label(body, bg=sk.paper, fg=sk.muted, font=self.f_tiny, cursor="hand2")
        self.strip_next.pack(side="left", padx=self.px(6))
        self.strip_item: TodoItem | None = None
        self.strip_box.bind("<Button-1>", lambda e: self.strip_tick_item())
        for w in (body, self.strip_more, self.strip_time, self.strip_text, self.strip_next):
            self.strip_draggable(w, resize=False)
        self.strip_draggable(edge, resize=True)
        for w in (self.strip_box, edge, body, self.strip_more, self.strip_time, self.strip_text, self.strip_next):
            self.bind_menu(w)
        self.render_strip()

    def strip_draggable(self, w: tk.Widget, resize: bool) -> None:
        """Click = open / close the card; drag = move along the taskbar (left edge: width)."""

        def press(e):
            self._strip_drag = {"x": e.x_root, "r": self.strip_place(), "moved": False}

        def motion(e):
            st = self._strip_drag
            if not st:
                return
            dx = e.x_root - st["x"]
            if not st["moved"] and abs(dx) <= 4:
                return
            st["moved"] = True
            if resize:
                width = max(taskbar.MIN_WIDTH, st["r"].width - dx)
                key = "strip_width_compact" if self.settings.get("strip_compact") else "strip_width"
                self.settings[key] = round(width / self.s)
            # the right edge stays put while resizing, so pin it in both cases
            right = st["r"].right + (0 if resize else dx)
            self.settings["strip_gap"] = max(0, round((self._bar.rect.right - right) / self.s))
            self.place_strip()
            if resize:
                self.render_strip()

        def release(e):
            st, self._strip_drag = self._strip_drag, None
            if not st:
                return
            if st["moved"]:
                self.anchor_card()
                self.save_settings()
            elif not resize:
                self.toggle_minimized()

        w.bind("<ButtonPress-1>", press)
        w.bind("<B1-Motion>", motion)
        w.bind("<ButtonRelease-1>", release)

    def strip_tick_item(self) -> None:
        if self.strip_item is not None:
            self.on_item_click(self.strip_item, self.strip_box, self.strip_text)

    def render_strip(self) -> None:
        if not self.strip or not self.strip.winfo_children():
            return
        sk, now = self.skin, dt.datetime.now()
        todo = [i for i in self.items if not (i.timed and i.timed.upcoming(now))]
        self.strip_item = item = todo[0] if todo and not self.error else None
        name, when, late = "", "", False
        if self.error:
            name = "to-do file problem"
        elif item is None:
            name = "all done for today" if self.loaded else "…"
        elif item.timed:
            name, late = item.timed.label, item.timed.overdue(now)
            when = f"{'LATE' if late else 'by'} {model.short_time(item.timed.time)}"
        else:
            name = item.text
        compact = self.settings.get("strip_compact")
        count = f"{len(todo)} left{'' if compact else ' today'}" if item else ""
        # Fit by measuring: the first item is shortened if it must be, the next ones are
        # listed only while they fit whole.
        room = self.strip_place().width - self.px(50) - self.f_small.measure(count) - self.f_small.measure(when) - self.px(18)
        while len(name) > 2 and self.f_item.measure(name) > room:
            name = name.rstrip("…")[:-1] + "…"
        room -= self.f_item.measure(name) + self.px(20)
        following = ""
        for i in todo[1:]:
            label = i.text
            if i.timed:
                label = f"{i.timed.label} {'LATE' if i.timed.overdue(now) else model.short_time(i.timed.time)}"
            longer = f"{following} · {label}" if following else f"then {label}"
            if self.f_tiny.measure(longer) > room:
                break
            following = longer
        self.strip_text.configure(text=name, font=self.f_item, fg=sk.ink if item else sk.muted)
        self.strip_time.configure(text=when, fg=sk.accent)
        self.strip_next.configure(text=following)
        self.strip_more.configure(text=count)
        self.draw_box(self.strip_box, int(self.strip_box.cget("width")), checked=item is None and not self.error)

    def strip_tick(self) -> None:
        """Keep the strip over the taskbar, which comes to the front whenever it is clicked."""
        try:
            self._strip_ticks += 1
            if self._strip_ticks % 20 == 1 and self.settings.get("taskbar") and not self._strip_drag:
                before = self._bar
                if not self._menu_open and not self.editing:
                    self.find_strip_bar()  # moved, came back or went away
                if self._bar and self._bar != before:
                    self.anchor_card()
            if self.strip and not self._menu_open:
                state = taskbar.state(self._strip_hwnd, self._bar)
                hide = state in ("fullscreen", "gone")
                if hide != self._strip_hidden:
                    self._strip_hidden = hide
                    taskbar.show(self._strip_hwnd, not hide)
                elif state == "below":
                    taskbar.raise_over(self._strip_hwnd, self._bar)
        finally:
            self.root.after(STRIP_MS, self.strip_tick)

    # ------------------------------------------------------------------ overdue flashing

    def _overdue(self) -> list[TodoItem]:
        now = dt.datetime.now()
        return [i for i in self.items if i.timed and i.timed.overdue(now)]

    def _timed_state(self) -> tuple:
        """What the clock alone changes in the list (part of the render key)."""
        now = dt.datetime.now()
        return tuple((i.timed.overdue(now), i.timed.upcoming(now)) for i in self.items if i.timed)

    def flash(self) -> None:
        """Swap the colours of the whole card or tile back and forth while anything is overdue."""
        try:
            if self._flash_saved is not None:
                saved, self._flash_saved = self._flash_saved, None
                for w, option, normal, flashed in saved:
                    # Skip widgets that are gone or were recoloured meanwhile (hover, status...).
                    if w.winfo_exists() and str(w.cget(option)) == flashed:
                        w.configure(**{option: normal})
            elif self._overdue():
                self._flash_saved = []
                if self.strip:
                    self._flash_on(self.strip)
                if not self.minimized or not self.strip:
                    self._flash_on(self.tile if self.minimized else self.card)
        finally:
            self.root.after(FLASH_MS, self.flash)

    def _flash_on(self, w: tk.Widget) -> None:
        if isinstance(w, (tk.Entry, DatePicker)):
            return  # stay readable while typing / picking
        sk = self.skin
        options = ["background"] + (["foreground"] if isinstance(w, tk.Label) else [])
        for option in options:
            normal = str(w.cget(option))
            flashed = sk.paper if option == "foreground" else sk.accent
            if option == "background" and normal != sk.paper:
                continue
            w.configure(**{option: flashed})
            self._flash_saved.append((w, option, normal, flashed))
        for child in w.winfo_children():
            self._flash_on(child)

    # ------------------------------------------------------------------ actions

    def on_item_click(self, item: TodoItem, box: tk.Canvas, lbl: tk.Label) -> None:
        if self.busy or self.editing:
            return
        if item.timed and item.timed.daily and item.timed.upcoming(dt.datetime.now()):
            self.set_status(f"starts {_short_date(item.timed.due)}")
            return
        self.busy = True
        self.draw_box(box, int(box.cget("width")), checked=True)
        lbl.configure(font=self.f_item_done, fg=self.skin.muted)
        self.root.after(COMPLETE_DELAY_MS, lambda: self.complete(item))

    def complete(self, item: TodoItem) -> None:
        done: list[Completion] = []
        daily = item.timed is not None and item.timed.daily

        def fn(text: str) -> str:
            if daily:
                return model.complete_daily(text, item.text, dt.datetime.now())
            new, completion = model.complete_item(text, item.text, item.section, dt.date.today())
            done[:] = [completion]
            return new

        def commit() -> None:
            self.busy = False
            self.hidden_done.discard(item.text)
            self._last_daily = (item.text, item.timed.due or dt.date.today()) if daily else None
            self.done_log += done

        def failed() -> None:
            self.busy = False

        def message() -> str:
            left = [i for i in self.items if i.text == item.text] if daily else []
            if left and not left[0].timed.upcoming(dt.datetime.now()):
                return f"caught up · today's is still due by {model.short_time(item.timed.time)}"
            return self.skin.flash

        self.edit(fn, message, commit, failed)

    # --- reordering (docs/SCOPE.md §13)

    def _siblings(self, item: TodoItem) -> list[TodoItem]:
        return [i for i in self.items if i.timed is None] if item.section == TODAY else self.rest

    def reorder(self, item: TodoItem, to_pos: int) -> None:
        sibs = self._siblings(item)
        if item not in sibs or self.busy or self.editing:
            return
        from_pos = sibs.index(item)
        self.edit(lambda t: model.reorder_item(t, item.section, item.text, from_pos, to_pos), "moved")

    def reorder_press(self, e, item: TodoItem) -> None:
        self._reorder = {"item": item, "y": e.y_root, "moved": False, "slot": None, "line": None}

    def _slot_at(self, item: TodoItem, y_root: int) -> tuple[int, int] | None:
        """(slot, line y in parent coords): the gap, counted in rows, the pointer is over."""
        rows = [r for r in self._pending_rows.get(item.section, []) if r.winfo_exists()]
        if not rows:
            return None
        slot = len(rows)
        for i, r in enumerate(rows):
            if y_root < r.winfo_rooty() + r.winfo_height() // 2:
                slot = i
                break
        if slot < len(rows):
            y = rows[slot].winfo_y() - self.px(2)
        else:
            y = rows[-1].winfo_y() + rows[-1].winfo_height() + self.px(1)
        return slot, y

    def reorder_motion(self, e) -> None:
        st = self._reorder
        if not st:
            return
        if not st["moved"]:
            if abs(e.y_root - st["y"]) <= 4:
                return
            st["moved"] = True
        item = st["item"]
        if item.timed is not None:
            return
        hit = self._slot_at(item, e.y_root)
        if hit is None:
            return
        st["slot"], y = hit
        rows = self._pending_rows[item.section]
        if st["line"] is None or not st["line"].winfo_exists():
            st["line"] = tk.Frame(rows[0].master, bg=self.skin.accent, height=self.px(2))
        st["line"].place(x=0, y=y, relwidth=1)
        st["line"].lift()

    def reorder_release(self, e, item: TodoItem, box: tk.Canvas, lbl: tk.Label) -> None:
        st, self._reorder = self._reorder, None
        if not st:
            return
        if st["line"] is not None and st["line"].winfo_exists():
            st["line"].destroy()
        if not st["moved"]:
            self.on_item_click(item, box, lbl)
            return
        sibs = self._siblings(item)
        if st["slot"] is not None and item in sibs:
            frm = sibs.index(item)
            slot = st["slot"]
            to = slot if slot <= frm else slot - 1
            if to != frm:
                self.reorder(item, to)
        self.render()

    def on_done_click(self, row: DoneRow) -> None:
        """Clicking a done item un-does it."""
        if self.busy or self.editing:
            return
        if row.completion is None:
            timed = row.item.timed
            if timed and timed.daily:
                due = dt.date.today()
                if self._last_daily and self._last_daily[0] == row.item.text:
                    due = self._last_daily[1]
                self.undo_daily(row.item.text, due)
                return
            self.edit(lambda text: model.uncheck_today_item(text, row.item.text), f"reopened: {row.item.text}")
        else:
            self.undo(row.completion)

    def undo(self, completion: Completion | None = None) -> None:
        """Move a completion (default: the latest shown one) back to Today."""
        if completion is None:
            logged = [r.completion for r in self.done_rows if r.completion is not None]
            if not logged:
                return
            completion = logged[-1]

        def commit() -> None:
            if completion in self.done_log:
                self.done_log.remove(completion)

        self.edit(lambda text: model.undo_completion(text, completion), f"undid: {completion.text}", commit)

    def undo_daily(self, text: str, due: dt.date) -> None:
        def commit() -> None:
            self._last_daily = None

        self.edit(lambda t: model.reopen_daily(t, text, due), "reopened", commit)

    def add_from_entry(self) -> None:
        text = self.entry.get()
        if self.entry.cget("fg") == self.skin.muted or not text.strip():
            return
        result: list = []
        log = list(self.done_log)
        self.entry.delete(0, "end")

        def fn(t: str) -> str:
            new, outcome, completion = model.add_to_today(t, text, log, dt.datetime.now())
            result[:] = [outcome, completion]
            return new

        def commit() -> None:
            if result[1] in self.done_log:
                self.done_log.remove(result[1])

        def message() -> str:
            typed = model.parse_typed(text, dt.datetime.now())
            when = ""
            if typed and result[0] != "exists":
                day = "" if typed.due == dt.date.today() else f"{_short_date(typed.due)} "
                when = f" · {typed.repeat} by {day}{model.short_time(typed.time)}"
            return {
                "exists": "already in Today",
                "unchecked": "reopened",
                "from_rest": "moved from Rest",
                "undone": "undid done",
                "from_done": "reopened from Done",
            }.get(result[0], "added") + when

        def failed() -> None:  # give the text back unless something new is being typed
            if self.entry.cget("fg") == self.skin.muted or not self.entry.get():
                self.entry.delete(0, "end")
                self.entry.insert(0, text)
                self.entry.configure(fg=self.skin.ink)

        self.edit(fn, message, commit, failed)

    # --- item menu actions (docs/SCOPE.md §10-14)

    def move(self, item: TodoItem, dst: str) -> None:
        self.edit(lambda t: model.move_item(t, item.text, item.section, dst), f"moved to {dst.title()}")

    def snooze(self, item: TodoItem, when: dt.date) -> None:
        self.edit(
            lambda t: model.schedule_item(t, item.text, item.section, when, dt.date.today()),
            "moved to Today" if when <= dt.date.today() else f"\u23f3 {_short_date(when)}",
        )

    def clear_schedule(self, item: TodoItem) -> None:
        self.edit(lambda t: model.clear_schedule(t, item.text), "schedule cleared")

    def delete(self, item: TodoItem) -> None:
        self.edit(lambda t: model.delete_item(t, item.section, item.text), f"deleted: {_clip(item.text)}")

    def clean_done(self) -> None:
        """Visual only: hide today's done rows. The file is never touched."""
        n = len(self.done_rows)
        self.done_log = []
        self.hidden_done.update(r.item.text for r in self.done_rows)
        self.save_settings()
        self.load(quiet=True)
        self.set_status(f"hid {n} done item{'s' if n != 1 else ''}")

    def start_edit(self, item: TodoItem) -> None:
        def submit(value: str) -> bool:
            if not value.strip() or " ".join(value.split()) == initial:
                return True  # empty / unchanged = cancel
            self.edit(lambda t: model.rename_item(t, item.section, item.text, value, dt.datetime.now()), "edited")
            return True

        initial = model.typed_form(item.timed, dt.date.today()) if item.timed else item.text
        hint = "Enter saves · Esc cancels" + (" · add \"by 11am\" or \"by monday 3pm\"" if item.section == TODAY else "")
        self.inline_field(item, initial, submit, hint)

    def pick_date(self, item: TodoItem) -> None:
        """*Pick date…*: a calendar below the item's list (Today items or the Rest list).
        Rendering is deferred while it is open, like the inline edit field."""
        if self.editing or (item.section, item.text) not in self._row_widgets:
            return
        sk, today = self.skin, dt.date.today()
        self.editing = True
        before = (self.root.winfo_x(), self.root.winfo_y())

        def close(when: dt.date | None) -> None:
            if cal.winfo_exists():
                cal.destroy()
            if self.outer is None or not self.card.winfo_exists():
                return  # rebuilt (skin change) while open
            self.editing = False
            self.rendered = None
            self.render()
            if moved:  # put the card back where it was before making room for the picker
                self.root.geometry(f"+{before[0]}+{before[1]}")
                self.ensure_on_screen(full=False)
                self.save_settings()
            if when is None:
                self.idle_status()
            else:
                self.snooze(item, when)

        cal = DatePicker(
            self.card, skin=sk, fonts={"item": self.f_item, "small": self.f_small, "tiny": self.f_tiny},
            px=self.px, title=f"SNOOZE · {_clip(item.text, 28)}", today=today,
            selected=item.scheduled if item.scheduled and item.scheduled > today else today + dt.timedelta(days=1),
            marked=item.scheduled, on_pick=close, on_cancel=lambda: close(None),
            on_error=lambda msg: self.set_status(msg, error=True),
        )
        anchor = self.items_area if item.section == TODAY else self.rest_frame
        cal.pack(fill="x", padx=self.px(12), pady=(self.px(2), self.px(6)), after=anchor)
        self.set_status(DATE_HINT, sticky=True)
        self.ensure_on_screen(full=True)  # the card grew: keep the picker visible
        moved = (self.root.winfo_x(), self.root.winfo_y()) != before
        self.root.focus_force()
        cal.focus()

    def inline_field(self, item: TodoItem, initial: str, submit: Callable[[str], bool], hint: str) -> None:
        """Replace the item's label by an Entry. ``submit`` returns False to keep it open."""
        found = self._row_widgets.get((item.section, item.text))
        if found is None or self.editing:
            return
        body, lbl = found
        sk = self.skin
        self.editing = True
        entry = tk.Entry(
            body, bg=sk.paper, fg=sk.ink, insertbackground=sk.ink, relief="flat", font=self.f_item,
            highlightthickness=1, highlightbackground=sk.accent, highlightcolor=sk.accent,
        )
        entry.insert(0, initial)
        entry.pack(fill="x", before=lbl)
        lbl.pack_forget()
        self.set_status(hint, sticky=True)
        closed = False

        def finish(save: bool) -> None:
            nonlocal closed
            if closed:
                return
            if save and submit(entry.get()) is False:
                entry.focus_force()
                return
            closed = True
            self.editing = False
            self.rendered = None
            self.render()
            if not save:
                self.idle_status()

        entry.bind("<Return>", lambda e: finish(True))
        entry.bind("<KP_Enter>", lambda e: finish(True))
        entry.bind("<Escape>", lambda e: finish(False))
        entry.bind("<FocusOut>", lambda e: self.root.after(150, lambda: finish(False) if not closed and self.root.focus_get() is not entry else None))
        self.root.focus_force()
        entry.focus_force()
        entry.icursor("end")
        entry.select_range(0, "end")

    def toggle_rest(self) -> None:
        self.rest_open = not self.rest_open
        self.render()
        self.ensure_on_screen(full=True)  # opening it may push the card off the bottom
        self.save_settings()

    def focus_entry(self) -> None:
        if self.minimized:
            self.toggle_minimized()
        self.root.focus_force()
        self.entry.focus_force()

    def _entry_focus_in(self, _=None) -> None:
        if self.entry.cget("fg") == self.skin.muted:
            self.entry.delete(0, "end")
            self.entry.configure(fg=self.skin.ink)

    def _entry_focus_out(self, _=None) -> None:
        if not self.entry.get():
            self.entry.insert(0, PLACEHOLDER)
            self.entry.configure(fg=self.skin.muted)

    def _entry_escape(self, _=None) -> None:
        self.entry.delete(0, "end")
        self.root.focus_set()  # moves focus off the entry -> placeholder returns

    def toggle_minimized(self) -> None:
        self.minimized = not self.minimized
        if self.strip:
            self.show_card()
            self.save_settings()
            return
        self.layout()
        self.ensure_on_screen(full=True)  # e.g. restoring near the bottom edge
        self.remember_position()
        self.save_settings()

    def restore(self) -> None:
        if self.minimized:
            self.toggle_minimized()

    def set_skin(self, key: str) -> None:
        self.skin = get_skin(key)
        self.build()
        self.save_settings()

    def change_file(self) -> None:
        """Pick another (or a new) Markdown file to back the card."""
        self._menu_open = True  # pause topmost/placement refresh so the card doesn't cover the dialog
        try:
            if compat.IS_MAC:
                try:
                    macos.activate()
                except (OSError, AttributeError, ValueError):
                    pass
            chosen = picker.choose_file(self.root, self.file.path, title="Change backing file")
        finally:
            self._menu_open = False
        if chosen is None or chosen == self.file.path:
            return
        self.file = TodoFile(chosen)
        self.settings["file"] = str(chosen)
        self.done_log = []  # completions belong to the old file
        self.hidden_done.clear()
        self._last_daily = None
        self.rendered = None
        self.last_sig = None
        self.loaded = False
        self.save_settings()
        self.load()

    def open_file(self) -> None:
        try:
            compat.open_path(self.file.path)
        except (OSError, subprocess.SubprocessError) as e:
            self.set_status(f"open failed: {e}", error=True)

    def show_menu(self, event, item: TodoItem | None = None, done_row: DoneRow | None = None) -> None:
        sk = self.skin
        menu = tk.Menu(self.root, tearoff=0)
        if done_row is not None:
            menu.add_command(label=f"Undo done: {_clip(done_row.item.text)}", command=lambda: self.on_done_click(done_row))
            menu.add_separator()
        elif item is not None and not self.editing:
            self.item_menu(menu, item)
            menu.add_separator()
        logged = [r.completion for r in self.done_rows if r.completion is not None]
        if self._last_daily is not None:
            text, due = self._last_daily
            menu.add_command(label=f"Undo done: {_clip(text)}", command=lambda: self.undo_daily(text, due))
        elif logged:
            last = logged[-1].text
            menu.add_command(label=f"Undo done: {last[:30]}{'…' if len(last) > 30 else ''}", command=self.undo)
        else:
            menu.add_command(label="Undo done", state="disabled")
        menu.add_command(label="Clean done items", command=self.clean_done)
        menu.add_separator()
        skins = tk.Menu(menu, tearoff=0)
        self._skin_var = tk.StringVar(value=sk.key)
        for s in SKINS:
            skins.add_radiobutton(
                label=s.label, value=s.key, variable=self._skin_var, command=lambda k=s.key: self.set_skin(k)
            )
        menu.add_cascade(label="Skins", menu=skins)
        display = tk.Menu(menu, tearoff=0)
        self._display_var = tk.StringVar(value=self.display_mode())
        modes = [("Card", "card"), ("Small tile", "tile")]
        bars = taskbar.monitor_names(taskbar.find())
        modes += [(f"Taskbar: {label}", bar.key) for label, bar in bars]
        modes += [(f"Compact taskbar: {label}", bar.key + COMPACT) for label, bar in bars]
        for i, (label, mode) in enumerate(modes):
            if i > 1 and (i - 2) % len(bars) == 0:
                display.add_separator()
            display.add_radiobutton(
                label=label, value=mode, variable=self._display_var, command=lambda m=mode: self.set_display(m)
            )
        menu.add_cascade(label="Display as", menu=display)
        menu.add_command(label="Automatic size", command=self.reset_size)
        menu.add_command(label="Reload now", command=self.load)
        menu.add_command(label=f"Open {self.file.path.name}", command=self.open_file)
        menu.add_command(label="Change backing file…", command=self.change_file)
        menu.add_separator()
        menu.add_command(label="Exit", command=self.exit)
        self._menu_open = True
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
            self._menu_open = False

    def item_menu(self, menu: tk.Menu, item: TodoItem) -> None:
        """Per-item actions at the top of the context menu."""
        today = dt.date.today()
        menu.add_command(label=_clip(item.text, 36), state="disabled")
        timed = item.timed
        if timed is not None:  # deadlines can't be snoozed or parked: that is the point of them
            for repeat, label in (
                ("daily", "Repeat every day"), ("weekdays", "Repeat Monday to Friday"), ("once", "One time only")
            ):
                if repeat != timed.repeat:
                    menu.add_command(label=label, command=lambda r=repeat: self.edit(
                        lambda t: model.set_repeat(t, item.text, r, dt.datetime.now()), "changed"))
            menu.add_command(
                label=f"Remove time (by {model.short_time(timed.time)})",
                command=lambda: self.edit(lambda t: model.clear_time(t, item.text), "time removed"),
            )
        elif item.section == TODAY and self.has_rest:
            menu.add_command(label="Move to Rest", command=lambda: self.move(item, REST))
        if item.section == REST:
            menu.add_command(label="Move to Today", command=lambda: self.move(item, TODAY))
        if self.has_rest and timed is None:
            snooze = tk.Menu(menu, tearoff=0)
            for days in range(1, 8):
                d = today + dt.timedelta(days=days)
                label = f"Tomorrow ({d:%a} {d.day})" if days == 1 else f"{d:%a} {d.day} {d:%b}"
                snooze.add_command(label=label, command=lambda d=d: self.snooze(item, d))
            d = today + dt.timedelta(days=14)
            snooze.add_command(label=f"In 2 weeks ({d:%a} {d.day} {d:%b})", command=lambda: self.snooze(item, d))
            snooze.add_separator()
            snooze.add_command(label="Pick date…", command=lambda: self.pick_date(item))
            menu.add_cascade(label="Reschedule" if item.scheduled else "Snooze until", menu=snooze)
        if item.scheduled is not None:
            menu.add_command(
                label=f"Clear schedule (\u23f3 {_short_date(item.scheduled)})", command=lambda: self.clear_schedule(item)
            )
        menu.add_command(label="Edit…", command=lambda: self.start_edit(item))
        confirm = tk.Menu(menu, tearoff=0)
        confirm.add_command(label=f'Delete "{_clip(item.text)}"', command=lambda: self.delete(item))
        menu.add_cascade(label="Delete", menu=confirm)

    # ------------------------------------------------------------------ lifecycle

    def save_settings(self) -> None:
        self.settings.update(
            skin=self.skin.key, minimized=self.minimized, rest_open=self.rest_open,
            hidden_done={"date": self._date, "items": sorted(self.hidden_done)},
            done_today={
                "date": self._date,
                "items": [
                    {"text": c.text, "original": list(c.original_block), "done": list(c.done_block), "section": c.section}
                    for c in self.done_log
                ],
            },
        )
        settings_mod.save(self.settings)

    def _load_hidden(self) -> set[str]:
        data = self.settings.get("hidden_done")
        if not isinstance(data, dict) or data.get("date") != _today_iso():
            return set()
        return {str(x) for x in data.get("items", [])}

    def _load_done_log(self) -> list[Completion]:
        data = self.settings.get("done_today")
        if not isinstance(data, dict) or data.get("date") != _today_iso():
            return []
        log = []
        for entry in data.get("items", []):
            try:
                section = REST if entry.get("section") == REST else TODAY
                log.append(Completion(str(entry["text"]), tuple(entry["original"]), tuple(entry["done"]), section))
            except (KeyError, TypeError, AttributeError):
                continue
        return log

    def exit(self) -> None:
        self.worker.finish(3.0)  # don't lose a click that is still being saved
        self.save_settings()
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(job)
        self.root.destroy()
