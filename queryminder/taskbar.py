"""Windows taskbars: where they are, and keeping a small window on top of one.

Windows 11 has no supported way to put anything *inside* the taskbar, so the strip is an
ordinary window lying over an empty part of it. ``strip_rect`` / ``monitor_names`` are pure."""

from __future__ import annotations

import sys
from dataclasses import dataclass

from .monitors import Rect

CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
MIN_WIDTH = 120
START_SPACE = 60  # px kept free on the left for the Start button


@dataclass(frozen=True)
class Taskbar:
    hwnd: int
    rect: Rect
    monitor: Rect
    primary: bool
    tray_left: int | None = None  # left edge of the notification area, if Windows tells

    @property
    def key(self) -> str:
        m = self.monitor
        return f"{m.left},{m.top},{m.right},{m.bottom}"


def strip_rect(bar: Rect, right_gap: int, width: int, margin: int) -> Rect:
    """A ``width`` px strip whose right edge is ``right_gap`` px from the taskbar's end."""
    room = bar.width - START_SPACE
    width = max(MIN_WIDTH, min(width, room))
    right = bar.right - max(0, min(right_gap, room - width))
    return Rect(right - width, bar.top + margin, right, bar.bottom - margin)


def monitor_names(bars: list[Taskbar]) -> list[tuple[str, Taskbar]]:
    """Menu labels, left to right."""
    bars = sorted(bars, key=lambda b: (b.monitor.left, b.monitor.top))
    names = {1: ["Monitor"], 2: ["Left monitor", "Right monitor"], 3: ["Left monitor", "Middle monitor", "Right monitor"]}
    labels = names.get(len(bars)) or [f"Monitor {i + 1}" for i in range(len(bars))]
    return [(label + (" (main)" if b.primary else ""), b) for label, b in zip(labels, bars)]


if sys.platform != "win32":

    def find() -> list[Taskbar]:
        return []

else:
    import ctypes
    from ctypes import wintypes

    _user = ctypes.WinDLL("user32")
    _dwm = ctypes.WinDLL("dwmapi")
    _HWND, _BOOL, _INT, _UINT = wintypes.HWND, wintypes.BOOL, ctypes.c_int, wintypes.UINT

    class _Info(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    for _name, _res, _args in (
        ("FindWindowExW", _HWND, (_HWND, _HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)),
        ("GetWindowRect", _BOOL, (_HWND, ctypes.POINTER(wintypes.RECT))),
        ("MonitorFromWindow", wintypes.HMONITOR, (_HWND, wintypes.DWORD)),
        ("GetMonitorInfoW", _BOOL, (wintypes.HMONITOR, ctypes.POINTER(_Info))),
        ("GetTopWindow", _HWND, (_HWND,)),
        ("GetWindow", _HWND, (_HWND, _UINT)),
        ("GetAncestor", _HWND, (_HWND, _UINT)),
        ("IsWindow", _BOOL, (_HWND,)),
        ("IsWindowVisible", _BOOL, (_HWND,)),
        ("IsIconic", _BOOL, (_HWND,)),
        ("GetWindowLongW", ctypes.c_long, (_HWND, _INT)),
        ("SetWindowLongW", ctypes.c_long, (_HWND, _INT, ctypes.c_long)),
        ("SetWindowPos", _BOOL, (_HWND, _HWND, _INT, _INT, _INT, _INT, _UINT)),
    ):
        _fn = getattr(_user, _name)
        _fn.restype, _fn.argtypes = _res, _args
    _dwm.DwmGetWindowAttribute.argtypes = (_HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)

    _NEXT, _PREV, _ROOT = 2, 3, 2
    _EXSTYLE, _TRANSPARENT, _TOOLWINDOW, _NOACTIVATE = -20, 0x20, 0x80, 0x08000000
    _NOSIZE, _NOMOVE, _KEEP_FOCUS, _SHOW, _HIDE = 0x1, 0x2, 0x10, 0x40, 0x80
    _TOPMOST = _HWND(-1)

    def _rect(r: wintypes.RECT) -> Rect:
        return Rect(r.left, r.top, r.right, r.bottom)

    def window_rect(hwnd: int) -> Rect | None:
        r = wintypes.RECT()
        return _rect(r) if _user.GetWindowRect(hwnd, ctypes.byref(r)) else None

    def find() -> list[Taskbar]:
        """The horizontal taskbars that exist now."""
        out = []
        for cls in CLASSES:
            hwnd = None
            while hwnd := _user.FindWindowExW(None, hwnd, cls, None):
                rect, info = window_rect(hwnd), _Info(size=ctypes.sizeof(_Info))
                mon = _user.MonitorFromWindow(hwnd, 2)
                if not rect or rect.width <= rect.height or not _user.GetMonitorInfoW(mon, ctypes.byref(info)):
                    continue
                tray = _user.FindWindowExW(hwnd, None, "TrayNotifyWnd", None)
                tray_rect = window_rect(tray) if tray else None
                out.append(Taskbar(
                    hwnd, rect, _rect(info.monitor), bool(info.flags & 1), tray_rect.left if tray_rect else None
                ))
        return out

    def prepare(widget_id: int) -> int:
        """Top-level handle of a Tk window, made not to take the keyboard focus when clicked."""
        hwnd = _user.GetAncestor(widget_id, _ROOT)
        style = _user.GetWindowLongW(hwnd, _EXSTYLE)
        _user.SetWindowLongW(hwnd, _EXSTYLE, style | _NOACTIVATE | _TOOLWINDOW)
        return hwnd

    def _covers(hwnd: int, monitor: Rect) -> bool:
        """A real full-screen window (not an invisible or click-through overlay)."""
        if not _user.IsWindowVisible(hwnd) or _user.IsIconic(hwnd):
            return False
        r = window_rect(hwnd)
        if not r or r.left > monitor.left or r.top > monitor.top or r.right < monitor.right or r.bottom < monitor.bottom:
            return False
        if _user.GetWindowLongW(hwnd, _EXSTYLE) & (_TRANSPARENT | _NOACTIVATE):
            return False
        cloaked = wintypes.DWORD()
        _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        return not cloaked.value

    def state(strip: int, bar: Taskbar) -> str:
        """``gone`` (no such taskbar any more), ``fullscreen`` (something covers it),
        ``below`` (the taskbar is over the strip) or ``ok``."""
        if not _user.IsWindow(bar.hwnd):
            return "gone"
        above, hwnd = False, _user.GetTopWindow(None)
        for _ in range(3000):  # top to bottom, until the taskbar
            if not hwnd or hwnd == bar.hwnd:
                break
            if hwnd == strip:
                above = True
            elif _covers(hwnd, bar.monitor):
                return "fullscreen"
            hwnd = _user.GetWindow(hwnd, _NEXT)
        return "ok" if above else "below"

    def raise_over(strip: int, bar: Taskbar) -> None:
        """Right above the taskbar, so menus and previews still open over the strip."""
        after = _user.GetWindow(bar.hwnd, _PREV) or _TOPMOST
        _user.SetWindowPos(strip, after, 0, 0, 0, 0, _NOMOVE | _NOSIZE | _KEEP_FOCUS)

    def show(strip: int, visible: bool) -> None:
        flags = _NOMOVE | _NOSIZE | _KEEP_FOCUS | (_SHOW if visible else _HIDE)
        _user.SetWindowPos(strip, _TOPMOST, 0, 0, 0, 0, flags)
