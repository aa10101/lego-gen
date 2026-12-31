import sys

import pytest

from app import background_window as bw


@pytest.mark.skipif(sys.platform != "win32", reason="Windows window handling")
def test_background_windows_only_targets_browser_processes():
    # every window it considers ours must belong to chrome.exe / msedge.exe, never e.g. an Electron IDE
    for hwnd in bw._chrome_windows():
        assert bw._process_name(hwnd) in bw._BROWSERS
    b = bw.BackgroundWindows()
    assert b.push(settle_s=0) == 0  # nothing launched -> nothing moved, and no exception
