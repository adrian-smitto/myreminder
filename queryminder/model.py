"""Pure, side-effect-free parsing and editing of the to-do Markdown file.

All functions take and return text with ``\\n`` line endings. File-level
concerns (encoding, BOM, CRLF, atomic writes) live in :mod:`queryminder.store`.

File convention (see docs/SCOPE.md):

    ## Today      <- pending items shown in the app
    ## Rest       <- everything else that is open (shown collapsed)
    ## Done       <- completed items, most recent at the top

An *item* is a top-level (unindented) ``- [ ] text`` line plus any following
indented, non-blank lines (sub-items / continuation lines). Items move as a
block so nested children are never orphaned.

An open top-level Rest item may end with a schedule marker ``⏳ YYYY-MM-DD``:
a one-shot "move me to Today on that date" alarm, stripped whenever the item
leaves Rest. Markers anywhere else are ignored (kept as plain text).

A *timed* item in Today has a deadline::

    - [ ] exercise ⏰ 11:00 🔁 every day 📅 2026-12-24 ✅ 2026-12-23

``📅`` is the day of the next open deadline and ``✅`` (daily items only) the day it was
last ticked. A daily item stays unchecked in Today for good: ticking it moves ``📅``
forward. "Done today" and "overdue" follow from the dates, so nothing has to reset the
item at midnight and every device sharing the file agrees. The item is identified by
``exercise ⏰ 11:00``, so the same text can exist at several times.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, replace
from typing import Iterable

TODAY = "today"
REST = "rest"
DONE = "done"
MARKER = "\u23f3"  # ⏳ (Obsidian Tasks "scheduled")
DONE_MARKER = "✅"  # ✅ (Obsidian Tasks "done"); written on items completed via the app

ITEM_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<bullet>[-*+]) \[(?P<mark>[ xX])\](?: (?P<text>.*))?$")
HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<title>.*?)\s*#*\s*$")
DONE_DATE_RE = re.compile(r"\s*✅\s*\d{4}-\d{2}-\d{2}\s*$")
UPDATED_RE = re.compile(r"^updated:\s*.*$")
MARKER_RE = re.compile(r"^(?P<text>.*?)\s*\u23f3\s*(?P<date>\d{4}-\d{2}-\d{2})\s*$")


CLOCK, REPEAT, DUE = "\u23f0", "\U0001f501", "\U0001f4c5"  # ⏰ 🔁 📅
TIMED_RE = re.compile(
    rf"^(?P<label>.*?)\s*{CLOCK}\s*(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)"
    rf"(?P<daily>\s*{REPEAT}\s*(?:every day|daily|(?P<week>every weekday)))?"
    rf"(?:\s*{DUE}\s*(?P<due>\d{{4}}-\d{{2}}-\d{{2}}))?"
    rf"(?:\s*{DONE_MARKER}\s*(?P<last>\d{{4}}-\d{{2}}-\d{{2}}))?\s*$"
)
# What the user types: "exercise by 11am", "exercise - (by 11:30 pm)", "call bank by monday 15:00"
BY_RE = re.compile(r"^(?P<label>.*[^\s(\-–—,])[\s\-–—,(]*[\s(]by\s+(?P<body>.+)$", re.IGNORECASE)
_TIME = (
    r"(?:(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*(?P<ap>[ap])\.?m\b\.?"
    r"|(?P<h24>[01]?\d|2[0-3]):(?P<m24>[0-5]\d)|(?P<word>noon|midnight))"
)
_REPEAT = r"(?P<rep>daily|every\s?day|once|(?P<week>(?:every\s+)?weekdays?|mon(?:day)?\s*(?:-|–|to)\s*fri(?:day)?))"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]


class TodoError(Exception):
    """Base error for model problems shown to the user."""


class SectionNotFound(TodoError):
    pass


class ItemNotFound(TodoError):
    pass


@dataclass(frozen=True)
class Timed:
    label: str
    time: dt.time
    daily: bool
    due: dt.date | None = None  # day of the next open deadline; None = not stamped yet
    last: dt.date | None = None  # day a daily item was last ticked
    weekdays: bool = False  # daily items only: Monday to Friday

    def first_day(self, day: dt.date) -> dt.date:
        """``day``, or the following Monday if this item skips weekends."""
        skip = 7 - day.weekday() if self.weekdays and day.weekday() >= 5 else 0
        return day + dt.timedelta(days=skip)

    @property
    def repeat(self) -> str:
        return "once" if not self.daily else "weekdays" if self.weekdays else "daily"

    @property
    def text(self) -> str:
        """Identity: label plus time."""
        return f"{self.label} {CLOCK} {self.time:%H:%M}"

    def render(self) -> str:
        out = self.text + (f" {REPEAT} every {'weekday' if self.weekdays else 'day'}" if self.daily else "")
        if self.due:
            out += f" {DUE} {self.due.isoformat()}"
        if self.daily and self.last:
            out += f" {DONE_MARKER} {self.last.isoformat()}"
        return out

    def overdue(self, now: dt.datetime) -> bool:
        return dt.datetime.combine(self.due or now.date(), self.time) <= now

    def upcoming(self, now: dt.datetime) -> bool:
        """Nothing to do today (ticked already, or starts later)."""
        return self.due is not None and self.due > now.date()

    def done_today(self, now: dt.datetime) -> bool:
        return self.daily and self.upcoming(now) and self.last == now.date()


@dataclass(frozen=True)
class TodoItem:
    text: str  # for open Rest items: without the schedule marker
    done: bool
    children: tuple[str, ...] = ()
    scheduled: dt.date | None = None  # open Rest items only
    section: str = TODAY
    timed: Timed | None = None  # Today items with a deadline


@dataclass(frozen=True)
class Completion:
    """What a completion changed; used to undo it."""

    text: str
    original_block: tuple[str, ...]
    done_block: tuple[str, ...]
    section: str = TODAY  # where the item came from (undo puts it back there)


@dataclass(frozen=True)
class Section:
    heading_index: int
    start: int  # first line after the heading
    end: int  # exclusive: next heading of same/higher level, or EOF
    level: int


# --------------------------------------------------------------------------- parsing


def _lines(text: str) -> list[str]:
    return text.split("\n")


def _join(lines: list[str]) -> str:
    return "\n".join(lines)


def _frontmatter_end(lines: list[str]) -> int:
    """Index of the first line after YAML frontmatter (0 if there is none)."""
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() in ("---", "..."):
                return i + 1
    return 0


def find_section(lines: list[str], name: str) -> Section | None:
    """Find a heading whose title equals ``name`` (case-insensitive)."""
    in_fence = False
    found: tuple[int, int] | None = None
    for i in range(_frontmatter_end(lines), len(lines)):
        line = lines[i]
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEADING_RE.match(line)
        if not m:
            continue
        level = len(m.group("hashes"))
        if found is not None and level <= found[1]:
            return Section(found[0], found[0] + 1, i, found[1])
        if found is None and m.group("title").strip().lower() == name:
            found = (i, level)
    if found is not None:
        return Section(found[0], found[0] + 1, len(lines), found[1])
    return None


def has_section(text: str, name: str) -> bool:
    return find_section(_lines(text), name) is not None


def _is_top_item(line: str) -> bool:
    m = ITEM_RE.match(line)
    return bool(m) and m.group("indent") == ""


def _block_end(lines: list[str], start: int, limit: int) -> int:
    """Exclusive end of the item block that starts at ``start``."""
    i = start + 1
    while i < limit and lines[i].strip() and lines[i][:1] in (" ", "\t"):
        i += 1
    return i


def _top_items(lines: list[str], sec: Section) -> list[tuple[int, int]]:
    """(start, end) spans of each top-level item in a section."""
    spans = []
    i = sec.start
    while i < sec.end:
        if _is_top_item(lines[i]):
            end = _block_end(lines, i, sec.end)
            spans.append((i, end))
            i = end
        else:
            i += 1
    return spans


def _item_text(line: str) -> str:
    """Full item text (including any marker)."""
    m = ITEM_RE.match(line)
    assert m
    return (m.group("text") or "").strip()


def _item_done(line: str) -> bool:
    m = ITEM_RE.match(line)
    assert m
    return m.group("mark") in "xX"


def split_marker(text: str) -> tuple[str, dt.date | None]:
    """``"call ⏳ 2026-10-28"`` -> ``("call", date(2026, 10, 28))``. Invalid dates are no marker."""
    m = MARKER_RE.match(text)
    if m:
        try:
            return m.group("text").strip(), dt.date.fromisoformat(m.group("date"))
        except ValueError:
            pass
    return text, None


def _iso(raw: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def parse_timed(text: str) -> Timed | None:
    m = TIMED_RE.match(text)
    if not m or not m.group("label"):
        return None
    return Timed(
        m.group("label"), dt.time(int(m.group("h")), int(m.group("m"))), bool(m.group("daily")),
        _iso(m.group("due")), _iso(m.group("last")), bool(m.group("week")),
    )


def _cut(pattern: str, body: str) -> tuple[re.Match | None, str]:
    """Find ``pattern`` at the end or start of ``body``; returns the match and what is left."""
    m = re.search(rf"(?:^|[\s,]){pattern}$", body) or re.match(rf"{pattern}(?=[\s,]|$)", body)
    return (m, (body[: m.start()] + " " + body[m.end():]).strip(" ,")) if m else (None, body)


def _parse_day(raw: str, now: dt.datetime, at: dt.time | None) -> dt.date | None:
    """``monday``, ``tomorrow``, ``jan 5``, ``5 jan 2027``, ``1/5``, ``2027-01-05``: the next one
    whose deadline is still ahead. Without a time (``at`` None) forms that are also ordinary
    text are refused, such as "cut by 1/2" or "dry by sun"."""
    s, today = " ".join(raw.replace(",", " ").split()), now.date()
    if s in ("today", "tonight"):
        return today
    if s in ("tomorrow", "tmr"):
        return today + dt.timedelta(days=1)
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", s):
        return parse_when(s, today)
    passed = at is not None and now >= dt.datetime.combine(today, at)

    after_today = s.startswith("next ")
    name = s.removeprefix("next ")
    for i, day in enumerate(_WEEKDAYS):
        if name == day or (at and len(name) >= 3 and day.startswith(name)):
            ahead = (i - today.weekday()) % 7
            return today + dt.timedelta(days=7 if ahead == 0 and (passed or after_today) else ahead)

    year = None
    if m := re.fullmatch(r"([a-z]{3,})\.? (\d{1,2})(?:st|nd|rd|th)?(?: (\d{4}))?", s):
        name, day, year = m.groups()
    elif m := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)? ([a-z]{3,})\.?(?: (\d{4}))?", s):
        day, name, year = m.groups()
    elif at and (m := re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?", s)):
        name, day, year = m.groups()
    else:
        return None
    if name.isdigit():
        month = int(name)
    else:
        month = next((i for i, full in enumerate(MONTHS, 1) if full.startswith(name) or name == "sept" == full[:4]), 0)
    for y in [int(year)] if year else range(today.year, today.year + 9):  # 9: Feb 29
        try:
            d = dt.date(y, month, int(day))
        except ValueError:
            continue
        if year or d > today or (d == today and not passed):
            return d
    return None


def _parse_typed(raw: str, now: dt.datetime, daily: bool) -> tuple[Timed | None, bool]:
    """``parse_typed`` plus whether a day was typed."""
    none = (None, False)
    m = BY_RE.match(" ".join(raw.split()))
    if not m:
        return none
    label = m.group("label")
    body = " ".join(re.sub(r"[()]", " ", m.group("body").lower()).split())
    rep, body = _cut(_REPEAT, body)
    clock, body = _cut(_TIME, body)
    at = None
    if clock is None:
        pass
    elif clock.group("word"):
        at = dt.time(12 if clock.group("word") == "noon" else 0)
    elif clock.group("h24") is not None:
        at = dt.time(int(clock.group("h24")), int(clock.group("m24")))
    else:
        h = int(clock.group("h"))
        if not 1 <= h <= 12:
            return none
        at = dt.time(h % 12 + (12 if clock.group("ap") == "p" else 0), int(clock.group("m") or 0))
    if at == dt.time(0):
        at = dt.time(23, 59)  # "by midnight" means the end of the day, not its start
    day = None
    if body:
        day = _parse_day(re.sub(r"^on | at$", "", body), now, at)
        if day is None:
            return none
        at, daily = at or dt.time(23, 59), False
    elif at is None:
        return none
    if rep:
        daily = rep.group("rep") != "once"
    t = Timed(label, at, daily, weekdays=bool(rep and rep.group("week")))
    late = now >= dt.datetime.combine(now.date(), at)
    return replace(t, due=t.first_day(day or now.date() + dt.timedelta(days=int(late)))), day is not None


def parse_typed(raw: str, now: dt.datetime, daily: bool = True) -> Timed | None:
    """``exercise by 11am`` -> Timed. Repeats daily unless ``once`` is typed (``daily`` is the
    default when neither is), or Monday to Friday with ``weekdays``. If the time already passed
    today, it starts tomorrow. With a day (``by monday 12pm``, ``by 3pm jan 5``) it is for that
    day only, unless a repeat is typed too; a day without a time means the end of that day."""
    return _parse_typed(raw, now, daily)[0]


def short_time(t: dt.time) -> str:
    """``11 AM``, ``9:30 PM``."""
    return f"{t.hour % 12 or 12}{f':{t.minute:02}' if t.minute else ''} {'PM' if t.hour >= 12 else 'AM'}"


def typed_form(t: Timed, today: dt.date) -> str:
    """The inverse of ``parse_typed``, for the edit field."""
    if not t.daily and t.due and t.due != today:
        soon = today < t.due < today + dt.timedelta(days=300)
        day = f"{t.due:%b} {t.due.day}" if soon else t.due.isoformat()
        return f"{t.label} by {day} {short_time(t.time)}"
    return f"{t.label} by {short_time(t.time)}{'' if t.repeat == 'daily' else ' ' + t.repeat}"


def _display_text(line: str, section: str) -> str:
    """Text an item is shown and identified by in ``section``."""
    text = _item_text(line)
    if section == REST and not _item_done(line):
        text = split_marker(text)[0]
    if section == TODAY:
        timed = parse_timed(text)
        text = timed.text if timed else text
    return text


def _with_text(line: str, text: str, mark: str | None = None) -> str:
    """Rebuild an item line with new text (and optionally a new checkbox mark)."""
    m = ITEM_RE.match(line)
    assert m
    mark = m.group("mark") if mark is None else mark
    return f"{m.group('indent')}{m.group('bullet')} [{mark}]" + (f" {text}" if text else "")


def _strip_marker(line: str) -> str:
    bare, when = split_marker(_item_text(line))
    return _with_text(line, bare) if when else line


def _strip_done_date(line: str) -> str:
    """Drop a trailing ``✅ YYYY-MM-DD`` from an item line."""
    return DONE_DATE_RE.sub("", line) if ITEM_RE.match(line) else line


def match_key(text: str) -> str:
    """Duplicate-detection key: markers removed, whitespace collapsed, case-folded."""
    text = DONE_DATE_RE.sub("", text)
    timed = parse_timed(text)
    if timed:
        text = timed.text
    return " ".join(split_marker(text)[0].split()).casefold()


def _require(lines: list[str], name: str) -> Section:
    sec = find_section(lines, name)
    if sec is None:
        raise SectionNotFound(f'No "## {name.title()}" section in the file')
    return sec


def _make_item(lines: list[str], start: int, end: int, section: str) -> TodoItem:
    line = lines[start]
    done = _item_done(line)
    scheduled = split_marker(_item_text(line))[1] if section == REST and not done else None
    return TodoItem(_display_text(line, section), done, tuple(lines[start + 1 : end]), scheduled, section,
                    parse_timed(_item_text(line)) if section == TODAY else None)


def pending_today(text: str) -> list[TodoItem]:
    """Unchecked top-level items under ``## Today``, in file order."""
    return [i for i in today_items(text) if not i.done]


def today_items(text: str) -> list[TodoItem]:
    """All top-level items under ``## Today`` (checked or not), in file order."""
    lines = _lines(text)
    sec = _require(lines, TODAY)
    return [_make_item(lines, s, e, TODAY) for s, e in _top_items(lines, sec)]


def rest_items(text: str) -> list[TodoItem]:
    """Open top-level items under ``## Rest`` (empty if there is no Rest)."""
    lines = _lines(text)
    sec = find_section(lines, REST)
    if sec is None:
        return []
    items = [_make_item(lines, s, e, REST) for s, e in _top_items(lines, sec)]
    return [i for i in items if not i.done]


def due_items(text: str, today: dt.date) -> list[TodoItem]:
    """Scheduled Rest items whose date is on or before ``today``."""
    return [i for i in rest_items(text) if i.scheduled is not None and i.scheduled <= today]


def completion_in_done(text: str, completion: Completion) -> bool:
    """True if the exact block written by ``completion`` is still in ``## Done``."""
    lines = _lines(text)
    done = find_section(lines, DONE)
    if done is None:
        return False
    target = list(completion.done_block)
    return any(lines[s:e] == target for s, e in _top_items(lines, done))


# --------------------------------------------------------------------------- editing


def _check_line(line: str) -> str:
    return _with_text(line, _item_text(line), "x") if ITEM_RE.match(line) else line


def _uncheck_line(line: str) -> str:
    return _with_text(line, _item_text(line), " ") if ITEM_RE.match(line) else line


def _remove_block(lines: list[str], start: int, end: int) -> list[str]:
    """Delete lines[start:end] without leaving a double blank line behind."""
    out = lines[:start] + lines[end:]
    if 0 < start < len(out) and not out[start - 1].strip() and not out[start].strip():
        del out[start]
    return out


def _insert_at_top(lines: list[str], sec: Section, block: list[str]) -> list[str]:
    """Insert ``block`` before the first top-level item of ``sec``.

    If the section has no items yet, append after the section's last
    non-blank line, keeping blank lines around the list.
    """
    spans = _top_items(lines, sec)
    if spans:
        at = spans[0][0]
        return lines[:at] + block + lines[at:]
    last = sec.heading_index
    for i in range(sec.start, sec.end):
        if lines[i].strip():
            last = i
    new_block = [""] + block
    after = last + 1
    if after < len(lines) and lines[after].strip():
        new_block.append("")
    return lines[:after] + new_block + lines[after:]


def _insert_top_of(lines: list[str], name: str, block: list[str]) -> list[str]:
    return _insert_at_top(lines, _require(lines, name), block)


def _find_pending(lines: list[str], section: str, item_text: str) -> tuple[int, int]:
    """Span of the first open item shown as ``item_text`` in ``section``."""
    sec = _require(lines, section)
    for start, end in _top_items(lines, sec):
        if not _item_done(lines[start]) and _display_text(lines[start], section) == item_text:
            return start, end
    raise ItemNotFound(f'"{item_text}" is no longer pending in {section.title()}')


def clean_item_text(raw: str) -> str:
    text = " ".join(raw.split())
    if not text:
        raise TodoError("Item text is empty")
    return text


def uncheck_today_item(text: str, item_text: str) -> str:
    """Un-tick a checked item that was left in ``## Today`` (in place)."""
    lines = _lines(text)
    sec = _require(lines, TODAY)
    for start, _end in _top_items(lines, sec):
        if _item_done(lines[start]) and _display_text(lines[start], TODAY) == item_text:
            lines[start] = _uncheck_line(lines[start])
            return _join(lines)
    raise ItemNotFound(f'"{item_text}" is not checked in Today')


def add_item(text: str, item_text: str) -> str:
    """Add a new unchecked item at the top of ``## Today`` (no duplicate check)."""
    item_text = clean_item_text(item_text)
    return _join(_insert_top_of(_lines(text), TODAY, [f"- [ ] {item_text}"]))


def add_to_today(
    text: str, item_text: str, done_today: Iterable[Completion] = (), now: dt.datetime | None = None
) -> tuple[str, str, Completion | None]:
    """Duplicate-aware add (docs/SCOPE.md §8).

    Returns ``(new_text, outcome, completion)``; ``outcome`` is one of
    ``exists``, ``unchecked``, ``from_rest``, ``undone``, ``from_done``, ``added``.
    ``completion`` is the entry of ``done_today`` that was undone (``undone`` only).
    With ``now``, typed deadlines (``... by 11am``) are understood.
    """
    item_text = clean_item_text(item_text)
    typed = parse_typed(item_text, now) if now else None
    if typed:
        item_text = typed.render()
    key = match_key(item_text)
    lines = _lines(text)
    today = _require(lines, TODAY)
    _require(lines, DONE)
    today_spans = _top_items(lines, today)
    for start, _end in today_spans:
        if not _item_done(lines[start]) and match_key(_item_text(lines[start])) == key:
            return text, "exists", None
    for start, _end in today_spans:
        if _item_done(lines[start]) and match_key(_item_text(lines[start])) == key:
            return uncheck_today_item(text, _display_text(lines[start], TODAY)), "unchecked", None
    rest = find_section(lines, REST)
    if rest is not None:
        for start, _end in _top_items(lines, rest):
            if not _item_done(lines[start]) and match_key(_item_text(lines[start])) == key:
                return move_item(text, _display_text(lines[start], REST), REST, TODAY), "from_rest", None
    for c in done_today:
        if match_key(c.text) == key and completion_in_done(text, c):
            return _undo_to(text, c, TODAY), "undone", c
    done = _require(lines, DONE)
    for start, end in _top_items(lines, done):
        if match_key(_item_text(lines[start])) == key:
            block = [_uncheck_line(_strip_done_date(_strip_marker(lines[start])))] + [_uncheck_line(x) for x in lines[start + 1 : end]]
            if typed:  # a new deadline, not the one it was done for
                block[0] = _with_text(block[0], item_text)
            remaining = _remove_block(lines, start, end)
            return _join(_insert_top_of(remaining, TODAY, block)), "from_done", None
    return add_item(text, item_text), "added", None


def complete_item(
    text: str, item_text: str, section: str = TODAY, today: dt.date | None = None
) -> tuple[str, Completion]:
    """Check the first pending item with ``item_text`` in ``section`` (Today or
    Rest) and move it (with its children, also checked) to the top of ``## Done``.
    A Rest schedule marker is dropped. If ``today`` is given, the item line gets
    a ``✅ YYYY-MM-DD`` completion date."""
    lines = _lines(text)
    _require(lines, DONE)
    start, end = _find_pending(lines, section, item_text)
    original = lines[start:end]
    first = _strip_marker(original[0]) if section == REST else original[0]
    if today is not None:
        first = f"{first} {DONE_MARKER} {today.isoformat()}"
    done_block = [_check_line(first)] + [_check_line(line) for line in original[1:]]
    remaining = _remove_block(lines, start, end)
    result = _insert_top_of(remaining, DONE, done_block)
    return _join(result), Completion(item_text, tuple(original), tuple(done_block), section)


def _undo_to(text: str, completion: Completion, section: str) -> str:
    """Move ``completion``'s done block back to the top of ``section`` as it was
    (marker only kept when going back to Rest)."""
    lines = _lines(text)
    done = _require(lines, DONE)
    _require(lines, section)
    target = list(completion.done_block)
    for start, end in _top_items(lines, done):
        if lines[start:end] == target:
            remaining = _remove_block(lines, start, end)
            block = list(completion.original_block)
            if section != REST:
                block[0] = _strip_marker(block[0]) if completion.section == REST else block[0]
            return _join(_insert_top_of(remaining, section, block))
    raise ItemNotFound(f'"{completion.text}" is no longer in Done')


def undo_completion(text: str, completion: Completion) -> str:
    """Move a completed block from ``## Done`` back to the top of the section it came
    from, exactly as it was (a Rest item gets its schedule marker back)."""
    section = completion.section
    if section == REST and not has_section(text, REST):
        section = TODAY
    return _undo_to(text, completion, section)


def move_item(text: str, item_text: str, src: str, dst: str) -> str:
    """Move an open item (with children) from ``src`` to the top of ``dst``;
    a Rest schedule marker is removed."""
    lines = _lines(text)
    _require(lines, dst)
    start, end = _find_pending(lines, src, item_text)
    block = [_strip_marker(lines[start]) if src == REST else lines[start]] + lines[start + 1 : end]
    remaining = _remove_block(lines, start, end)
    return _join(_insert_top_of(remaining, dst, block))


def schedule_item(text: str, item_text: str, section: str, when: dt.date, today: dt.date) -> str:
    """Snooze until ``when``: Today item -> top of Rest with marker; Rest item ->
    marker set/replaced in place. ``when <= today`` means "move to Today now"."""
    lines = _lines(text)
    if when <= today:
        if section == TODAY:
            _find_pending(lines, TODAY, item_text)  # still raise if it is gone
            return text
        return move_item(text, item_text, REST, TODAY)
    _require(lines, REST)
    start, end = _find_pending(lines, section, item_text)
    bare = split_marker(_item_text(lines[start]))[0] if section == REST else _item_text(lines[start])
    first = _with_text(lines[start], f"{bare} {MARKER} {when.isoformat()}")
    if section == REST:
        lines[start] = first
        return _join(lines)
    block = [first] + lines[start + 1 : end]
    remaining = _remove_block(lines, start, end)
    return _join(_insert_top_of(remaining, REST, block))


def clear_schedule(text: str, item_text: str) -> str:
    lines = _lines(text)
    start, _end = _find_pending(lines, REST, item_text)
    lines[start] = _strip_marker(lines[start])
    return _join(lines)


def promote_due(text: str, today: dt.date) -> tuple[str, list[str]]:
    """Move every scheduled Rest item due on/before ``today`` to the top of Today
    (keeping their order), markers removed. Returns the new text and moved texts."""
    lines = _lines(text)
    rest = find_section(lines, REST)
    if rest is None or find_section(lines, TODAY) is None:
        return text, []
    moved: list[str] = []
    blocks: list[str] = []
    for start, end in reversed(_top_items(lines, rest)):  # bottom-up: spans stay valid
        line = lines[start]
        if _item_done(line):
            continue
        bare, when = split_marker(_item_text(line))
        if when is not None and when <= today:
            moved.insert(0, bare)
            blocks[:0] = [_strip_marker(line)] + lines[start + 1 : end]
            lines = _remove_block(lines, start, end)
    if not moved:
        return text, []
    return _join(_insert_top_of(lines, TODAY, blocks)), moved


# --------------------------------------------------------------------------- deadlines


def _set_timed(text: str, item_text: str, change) -> str:
    lines = _lines(text)
    start, _end = _find_pending(lines, TODAY, item_text)
    timed = parse_timed(_item_text(lines[start]))
    if timed is None:
        raise ItemNotFound(f'"{item_text}" has no time')
    lines[start] = _with_text(lines[start], change(timed))
    return _join(lines)


def _ticked(t: Timed, now: dt.datetime) -> Timed:
    if t.upcoming(now):
        return t  # already ticked, e.g. on another device
    today = now.date()
    if t.due is not None and t.due < today == t.first_day(today) and now < dt.datetime.combine(today, t.time):
        return replace(t, due=today, last=t.due)  # an earlier day's; today's is still to come
    return replace(t, due=t.first_day(today + dt.timedelta(days=1)), last=today)


def complete_daily(text: str, item_text: str, now: dt.datetime) -> str:
    """Tick a daily item: every deadline that already passed is settled, or today's if
    nothing is late. A missed yesterday ticked this morning leaves today's deadline open."""
    return _set_timed(text, item_text, lambda t: _ticked(t, now).render())


def reopen_daily(text: str, item_text: str, due: dt.date) -> str:
    """Undo ``complete_daily``: the deadline of ``due`` is open again."""
    return _set_timed(text, item_text, lambda t: replace(t, due=due, last=None).render())


def _reschedule(t: Timed, now: dt.datetime) -> Timed:
    """The next deadline after the repeat changed: a Mon-Fri item waiting for Monday that
    becomes daily is due on the weekend already. A missed earlier day stays overdue."""
    today = now.date()
    if t.due is None or t.due < today:
        return t
    if t.due == today:
        return replace(t, due=t.first_day(today))
    over = t.last == today or now >= dt.datetime.combine(today, t.time)
    return replace(t, due=t.first_day(today + dt.timedelta(days=int(over))))


def set_repeat(text: str, item_text: str, repeat: str, now: dt.datetime) -> str:
    """``repeat``: ``daily``, ``weekdays`` or ``once``."""

    def change(t: Timed) -> str:
        t = replace(t, daily=repeat != "once", weekdays=repeat == "weekdays")
        return _reschedule(t, now).render()

    return _set_timed(text, item_text, change)


def clear_time(text: str, item_text: str) -> str:
    return _set_timed(text, item_text, lambda t: t.label)


def settle_timed(text: str, now: dt.datetime) -> str:
    """Tidy timed items edited outside the app: a missing ``📅`` becomes today, and a daily
    item ticked ``[x]`` in Obsidian counts as ticked here (unchecked, moved forward)."""
    lines = _lines(text)
    sec = find_section(lines, TODAY)
    if sec is None:
        return text
    for start, _end in _top_items(lines, sec):
        t = parse_timed(_item_text(lines[start]))
        if t is None:
            continue
        new, mark = t if t.due else replace(t, due=t.first_day(now.date())), None
        if t.daily and _item_done(lines[start]):
            new, mark = _ticked(new, now), " "
        if new != t or mark:
            lines[start] = _with_text(lines[start], new.render(), mark)
    return _join(lines)


def done_on(text: str, day: dt.date) -> list[Completion]:
    """Items in Done completed on ``day`` by any device (from their ``✅`` date), oldest first."""
    lines = _lines(text)
    sec = find_section(lines, DONE)
    out = []
    for start, end in _top_items(lines, sec) if sec else []:
        raw = _item_text(lines[start])
        if not _item_done(lines[start]) or not re.search(rf"{DONE_MARKER}\s*{day.isoformat()}\s*$", raw):
            continue
        block = lines[start:end]
        original = [_uncheck_line(_strip_done_date(block[0]))] + [_uncheck_line(x) for x in block[1:]]
        out.append(Completion(_display_text(original[0], TODAY), tuple(original), tuple(block)))
    return out[::-1]


def rename_item(text: str, section: str, old: str, new: str, now: dt.datetime | None = None) -> str:
    """Change an open item's own text; checkbox, children and Rest marker are kept.
    In Today, with ``now``, the typed text also sets, changes or removes the deadline."""
    new = clean_item_text(new)
    lines = _lines(text)
    start, _end = _find_pending(lines, section, old)
    if section == TODAY and now:
        before = parse_timed(_item_text(lines[start]))
        typed, day_typed = _parse_typed(new, now, daily=before.daily if before else True)
        if typed:
            same = before and typed.time == before.time and (before.daily or before.due == now.date())
            if before and not day_typed and (same or before.done_today(now)):
                typed = replace(typed, due=before.due, last=before.last)
                if typed.repeat != before.repeat:
                    typed = _reschedule(typed, now)
            new = typed.render()
    if section == REST:
        when = split_marker(_item_text(lines[start]))[1]
        if when is not None and split_marker(new)[1] is None:
            new = f"{new} {MARKER} {when.isoformat()}"
    lines[start] = _with_text(lines[start], new)
    return _join(lines)


def reorder_item(text: str, section: str, item_text: str, from_pos: int, to_pos: int) -> str:
    """Move an open item (with children) inside ``section`` (Today or Rest).

    Positions count the section's open top-level items in file order; ``to_pos`` is
    the item's index among them after the move. ``from_pos`` must hold ``item_text``
    (guards against a file that changed under us). Checked items and anything else
    in the section stay where they are; schedule markers are kept. Timed Today items
    are shown sorted by deadline, so they are not counted and can't be moved."""

    def movable(ls: list[str], s: int) -> bool:
        return not _item_done(ls[s]) and not (section == TODAY and parse_timed(_item_text(ls[s])))

    lines = _lines(text)
    sec = _require(lines, section)
    open_spans = [(s, e) for s, e in _top_items(lines, sec) if movable(lines, s)]
    if not 0 <= from_pos < len(open_spans) or _display_text(lines[open_spans[from_pos][0]], section) != item_text:
        raise ItemNotFound(f'"{item_text}" is no longer at that position in {section.title()}')
    if not 0 <= to_pos < len(open_spans):
        raise TodoError("Invalid position")
    if to_pos == from_pos:
        return text
    start, end = open_spans[from_pos]
    block = lines[start:end]
    rest_lines = lines[:start] + lines[end:]
    sec2 = _require(rest_lines, section)
    spans = [(s, e) for s, e in _top_items(rest_lines, sec2) if movable(rest_lines, s)]
    at = spans[to_pos][0] if to_pos < len(spans) else spans[-1][1]
    return _join(rest_lines[:at] + block + rest_lines[at:])


NEW_FILE_TEMPLATE = "# To-dos\n\n## Today\n\n## Rest\n\n## Done\n"


def ensure_sections(text: str, names: Iterable[str] = (TODAY, DONE)) -> str:
    """Append any missing ``## <Name>`` sections (in the order given) at the end."""
    out = text
    for name in names:
        if find_section(_lines(out), name) is None:
            out = out.rstrip("\n") + ("\n\n" if out.strip() else "") + f"## {name.title()}\n"
    return out if out == text else out.rstrip("\n") + "\n"


def delete_item(text: str, section: str, item_text: str) -> str:
    """Remove an open item with its children."""
    lines = _lines(text)
    start, end = _find_pending(lines, section, item_text)
    return _join(_remove_block(lines, start, end))


# --------------------------------------------------------------------------- dates

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_when(raw: str, today: dt.date) -> dt.date | None:
    """Parse *Pick date…* input: ``2026-10-28``, ``10-28`` / ``10/28`` (next
    occurrence), ``fri`` / ``friday`` (next occurrence after today), ``+3`` /
    ``3d``, ``today``, ``tomorrow`` / ``tom``. Returns None if not understood."""
    s = raw.strip().lower()
    if not s:
        return None
    if s == "today":
        return today
    if s in ("tomorrow", "tom", "tmr"):
        return today + dt.timedelta(days=1)
    m = re.fullmatch(r"\+(\d{1,3})d?|(\d{1,3})d", s)
    if m:
        return today + dt.timedelta(days=int(m.group(1) or m.group(2)))
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})", s)
    if m:
        try:
            d = dt.date(today.year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
        return d if d >= today else d.replace(year=today.year + 1)
    if len(s) >= 3:
        for i, name in enumerate(_WEEKDAYS):
            if name.startswith(s):
                return today + dt.timedelta(days=(i - today.weekday()) % 7 or 7)
    return None


def touch_updated(text: str, date_iso: str) -> str:
    """Set ``updated:`` in the YAML frontmatter, if both exist."""
    lines = _lines(text)
    end = _frontmatter_end(lines)
    for i in range(1, max(end - 1, 1)):
        if UPDATED_RE.match(lines[i]):
            lines[i] = f"updated: {date_iso}"
            return _join(lines)
    return text
