"""Keep the scraping browser visible but in the background (Windows).

Chrome activates its window when Playwright opens it, which steals focus from whatever
the user is working in. There is no Chrome flag for "visible but inactive", so after a
browser window or page is created we:
  1. find the Chrome windows that did not exist before the launch,
  2. move them to the bottom of the z-order without activating them (still visible,
     possibly covered by other windows),
  3. give the foreground back to the window that was active before.

On other platforms these functions do nothing.
"""
from __future__ import annotations

import logging
import sys
import time

logger = logging.getLogger("lego.window")

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _EnumWindows = _user32.EnumWindows
    _EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _HWND_BOTTOM = wintypes.HWND(1)
    _SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
    _VK_MENU, _KEYEVENTF_KEYUP = 0x12, 0x0002

    def _class_name(hwnd) -> str:
        buf = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(hwnd, buf, 64)
        return buf.value

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _BROWSERS = ("chrome.exe", "msedge.exe")

    def _process_name(hwnd) -> str:
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value.rsplit("\\", 1)[-1].lower()
            return ""
        finally:
            _kernel32.CloseHandle(h)

    def _chrome_windows() -> set[int]:
        """Visible top-level windows of Chrome/Edge processes.

        The class name alone is not enough: Electron apps (VS Code, Kiro, ...) use the same
        "Chrome_WidgetWin_1" class.
        """
        found: set[int] = set()

        def cb(hwnd, _):
            if (_user32.IsWindowVisible(hwnd) and _class_name(hwnd) == "Chrome_WidgetWin_1"
                    and _process_name(hwnd) in _BROWSERS):
                found.add(int(hwnd))
            return True

        _EnumWindows(_EnumProc(cb), 0)
        return found

    def _restore_foreground(hwnd: int) -> None:
        if not hwnd or not _user32.IsWindow(hwnd):
            return
        # Windows only lets the process that received the last input change the foreground;
        # a synthetic ALT key press satisfies that rule (standard workaround).
        _user32.keybd_event(_VK_MENU, 0, 0, 0)
        _user32.keybd_event(_VK_MENU, 0, _KEYEVENTF_KEYUP, 0)
        _user32.SetForegroundWindow(hwnd)


class BackgroundWindows:
    """Snapshot before launching; call push() after each window/page is created."""

    def __init__(self) -> None:
        self.enabled = sys.platform == "win32"
        if not self.enabled:
            return
        self.foreground = int(_user32.GetForegroundWindow() or 0)
        self.before = _chrome_windows()
        self.ours: set[int] = set()

    def push(self, settle_s: float = 0.3) -> int:
        """Send our new Chrome windows behind the others and restore the user's window."""
        if not self.enabled:
            return 0
        try:
            time.sleep(settle_s)  # the window appears slightly after the Playwright call returns
            self.ours |= _chrome_windows() - self.before
            for hwnd in self.ours:
                _user32.SetWindowPos(hwnd, _HWND_BOTTOM, 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE)
            if self.foreground and self.foreground not in self.ours:
                _restore_foreground(self.foreground)
            return len(self.ours)
        except Exception as e:  # never let window cosmetics break a lookup
            logger.debug("could not move browser window to the background: %s", e)
            return 0
