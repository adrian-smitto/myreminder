"""Inline month calendar for *Snooze until ▸ Pick date…*.

``DatePicker`` is a skinned ``tk.Frame`` the card packs below its item list; the
date arithmetic it needs (``month_weeks``, ``shift_month``, ``move_selection``) is
pure and unit tested. Past days can't be picked; today can (= *Move to Today*).
"""

from __future__ import annotations

import calendar
import datetime as dt
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable

from . import model

FIRST_WEEKDAY = calendar.SUNDAY
WEEKS = 6  # rows always shown, so the picker doesn't change height between months
TYPE_HINT = "fri · +3 · 10-28"


def shift_month(year: int, month: int, n: int) -> tuple[int, int]:
    """``(year, month)`` moved by ``n`` months."""
    i = year * 12 + (month - 1) + n
    return i // 12, i % 12 + 1


def month_weeks(year: int, month: int, first_weekday: int = FIRST_WEEKDAY) -> list[list[dt.date]]:
    """``WEEKS`` rows of 7 dates covering the month, padded with the neighbouring months."""
    weeks = calendar.Calendar(first_weekday).monthdatescalendar(year, month)
    while len(weeks) < WEEKS:
        start = weeks[-1][-1] + dt.timedelta(days=1)
        weeks.append([start + dt.timedelta(days=i) for i in range(7)])
    return weeks


def move_selection(selected: dt.date, days: int = 0, months: int = 0, today: dt.date | None = None) -> dt.date:
    """Selection moved by ``days`` and/or ``months`` (day clamped to the month's length),
    never before ``today``."""
    d = selected + dt.timedelta(days=days)
    if months:
        y, m = shift_month(d.year, d.month, months)
        d = dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))
    return max(d, today) if today is not None else d


class DatePicker(tk.Frame):
    """``on_pick(date)`` / ``on_cancel()`` are called once; the owner destroys the widget."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        skin,
        fonts: dict[str, tkfont.Font],
        px: Callable[[float], int],
        title: str,
        today: dt.date,
        selected: dt.date,
        marked: dt.date | None,
        on_pick: Callable[[dt.date], None],
        on_cancel: Callable[[], None],
        on_error: Callable[[str], None],
    ):
        super().__init__(parent, bg=skin.paper, highlightthickness=1, highlightbackground=skin.accent)
        self.skin, self.px = skin, px
        self.today = today
        self.selected = max(selected, today)
        self.marked = marked  # the item's current schedule, if any
        self.view = (self.selected.year, self.selected.month)
        self.on_pick, self.on_cancel, self.on_error = on_pick, on_cancel, on_error
        self.closed = False
        self.f_day = fonts["item"]
        self.f_head = fonts["small"]
        self.f_tiny = fonts["tiny"]
        self.f_today = self.f_day.copy()
        self.f_today.configure(weight="bold")
        self.f_marked = self.f_day.copy()
        self.f_marked.configure(underline=True)
        sk = skin

        top = tk.Frame(self, bg=sk.paper)
        top.pack(fill="x", padx=px(6), pady=(px(4), 0))
        tk.Label(top, text=title, bg=sk.paper, fg=sk.accent, font=self.f_head, anchor="w").pack(
            side="left", fill="x", expand=True
        )
        close = tk.Label(top, text="×", bg=sk.paper, fg=sk.muted, font=self.f_head, cursor="hand2")
        close.pack(side="right")
        self._button(close, self.cancel)

        nav = tk.Frame(self, bg=sk.paper)
        nav.pack(fill="x", padx=px(6), pady=(px(2), 0))
        self.prev = tk.Label(nav, text="‹", bg=sk.paper, fg=sk.ink, font=self.f_today, cursor="hand2", width=2)
        self.prev.pack(side="left")
        self.next = tk.Label(nav, text="›", bg=sk.paper, fg=sk.ink, font=self.f_today, cursor="hand2", width=2)
        self.next.pack(side="right")
        self.month_lbl = tk.Label(nav, text="", bg=sk.paper, fg=sk.ink, font=self.f_head)
        self.month_lbl.pack(side="left", fill="x", expand=True)
        self._button(self.prev, lambda: self.go_month(-1))
        self._button(self.next, lambda: self.go_month(1))

        grid = tk.Frame(self, bg=sk.paper)
        grid.pack(fill="x", padx=px(6), pady=(px(2), 0))
        for col in range(7):
            grid.columnconfigure(col, weight=1, uniform="day")
            name = calendar.day_abbr[(FIRST_WEEKDAY + col) % 7][:2]
            tk.Label(grid, text=name, bg=sk.paper, fg=sk.muted, font=self.f_tiny).grid(row=0, column=col)
        self.cells: list[list[tk.Label]] = []
        self.cell_dates: dict[tk.Label, dt.date] = {}
        for r in range(WEEKS):
            row = []
            for col in range(7):
                c = tk.Label(grid, text="", bg=sk.paper, font=self.f_day, padx=0, pady=px(1))
                c.grid(row=r + 1, column=col, sticky="nsew", padx=px(1), pady=px(1))
                c.bind("<Button-1>", lambda e, c=c: self.click(c))
                c.bind("<Enter>", lambda e, c=c: self.hover(c, True))
                c.bind("<Leave>", lambda e, c=c: self.hover(c, False))
                row.append(c)
            self.cells.append(row)

        typed = tk.Frame(self, bg=sk.paper)
        typed.pack(fill="x", padx=px(6), pady=(px(4), px(6)))
        tk.Label(typed, text="or type", bg=sk.paper, fg=sk.muted, font=self.f_tiny).pack(side="left")
        self.entry = tk.Entry(
            typed, bg=sk.paper, fg=sk.ink, insertbackground=sk.ink, relief="flat", font=self.f_day,
            highlightthickness=1, highlightbackground=sk.muted, highlightcolor=sk.accent, width=12,
        )
        self.entry.pack(side="left", fill="x", expand=True, padx=(px(6), 0))
        tk.Label(typed, text=TYPE_HINT, bg=sk.paper, fg=sk.muted, font=self.f_tiny).pack(side="left", padx=(px(6), 0))
        e = self.entry
        e.bind("<KeyRelease>", self.typed)
        e.bind("<Return>", lambda ev: self.confirm())
        e.bind("<KP_Enter>", lambda ev: self.confirm())
        e.bind("<Escape>", lambda ev: self.cancel())
        e.bind("<Up>", lambda ev: self.step(days=-7))
        e.bind("<Down>", lambda ev: self.step(days=7))
        e.bind("<Prior>", lambda ev: self.step(months=-1))
        e.bind("<Next>", lambda ev: self.step(months=1))
        e.bind("<Left>", lambda ev: self.step(days=-1) if not e.get() else None)
        e.bind("<Right>", lambda ev: self.step(days=1) if not e.get() else None)
        e.bind("<FocusOut>", lambda ev: self.after(150, self._focus_check))
        self.draw()

    # ------------------------------------------------------------------ helpers

    def _button(self, w: tk.Label, fn: Callable[[], None]) -> None:
        w.bind("<Button-1>", lambda e: fn())
        w.bind("<Enter>", lambda e: w.configure(fg=self.skin.accent))
        w.bind("<Leave>", lambda e: w.configure(fg=self.skin.muted if w.cget("text") == "×" else self.skin.ink))

    def focus(self) -> None:
        self.entry.focus_force()

    def _focus_check(self) -> None:
        """The card lost focus (clicked another app, or the add field): cancel."""
        if self.closed or not self.winfo_exists():
            return
        focused = self.focus_get()
        if focused is not self.entry:
            self.cancel()

    def _style(self, c: tk.Label, d: dt.date, hover: bool = False) -> None:
        sk = self.skin
        past = d < self.today
        in_month = (d.year, d.month) == self.view
        if d == self.selected:
            bg, fg = sk.accent, sk.paper
        else:
            bg = sk.paper
            fg = sk.muted if past or not in_month else (sk.accent if hover or d == self.marked else sk.ink)
        font = self.f_today if d == self.today else (self.f_marked if d == self.marked else self.f_day)
        c.configure(text=str(d.day), bg=bg, fg=fg, font=font, cursor="arrow" if past else "hand2")

    # ------------------------------------------------------------------ drawing / actions

    def draw(self) -> None:
        y, m = self.view
        self.month_lbl.configure(text=dt.date(y, m, 1).strftime("%B %Y").upper())
        first_view = (self.today.year, self.today.month)
        self.prev.configure(text="" if self.view <= first_view else "‹", cursor="arrow" if self.view <= first_view else "hand2")
        self.cell_dates = {}
        for row, week in zip(self.cells, month_weeks(y, m)):
            for c, d in zip(row, week):
                self.cell_dates[c] = d
                self._style(c, d)

    def hover(self, c: tk.Label, inside: bool) -> None:
        d = self.cell_dates.get(c)
        if d is not None and d >= self.today:
            self._style(c, d, hover=inside)

    def go_month(self, n: int) -> None:
        view = shift_month(*self.view, n)
        if view < (self.today.year, self.today.month):
            return
        self.view = view
        self.draw()
        self.focus()

    def select(self, d: dt.date) -> None:
        self.selected = max(d, self.today)
        self.view = (self.selected.year, self.selected.month)
        self.draw()

    def step(self, days: int = 0, months: int = 0) -> str:
        self.entry.delete(0, "end")
        self.select(move_selection(self.selected, days, months, self.today))
        return "break"

    def typed(self, event=None) -> None:
        """Typed text that parses (see ``model.parse_when``) previews its date."""
        when = model.parse_when(self.entry.get(), self.today)
        if when is not None:
            self.select(when)

    def click(self, c: tk.Label) -> None:
        d = self.cell_dates.get(c)
        if d is not None and d >= self.today:
            self.pick(d)

    def confirm(self) -> None:
        raw = self.entry.get()
        if raw.strip():
            when = model.parse_when(raw, self.today)
            if when is None:
                self.on_error(f"? try {TYPE_HINT} · 2026-10-28")
                return
            self.pick(when)  # a past date = Move to Today, as before
        else:
            self.pick(self.selected)

    def pick(self, d: dt.date) -> None:
        if not self.closed:
            self.closed = True
            self.on_pick(d)

    def cancel(self) -> None:
        if not self.closed:
            self.closed = True
            self.on_cancel()
