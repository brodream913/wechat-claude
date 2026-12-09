"""Send a message by driving the real WeChat for Windows app.

This types into WeChat the way a person would: open the chat with the search
box (Ctrl+F), paste the text, press Enter.  Nothing is injected into WeChat and
no network protocol is faked.  The caller confirms delivery afterwards by
reading the message back from WeChat's own database.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import time

IS_WINDOWS = os.name == "nt"


class SendError(RuntimeError):
    pass


def _weixin_windows() -> list[tuple[int, int]]:
    """(hwnd, area) of visible top-level windows owned by Weixin.exe."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    found: list[tuple[int, int]] = []

    def process_name(pid: int) -> str:
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = wt.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
            return ""
        finally:
            kernel32.CloseHandle(handle)

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if process_name(pid.value) != "weixin.exe":
            return True
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        if area > 200 * 200:
            found.append((hwnd, area))
        return True

    user32.EnumWindows(callback, 0)
    found.sort(key=lambda item: item[1], reverse=True)
    return found


def _main_window() -> int:
    windows = _weixin_windows()
    if windows:
        return windows[0][0]
    # WeChat may be minimised to the tray: starting it again shows the window.
    try:
        from wxexport.win.config import detect_install
        install = detect_install()
    except Exception:  # noqa: BLE001
        install = None
    if install is None:
        raise SendError("WeChat is not open. Open WeChat and log in, then try again.")
    subprocess.Popen([str(install.executable)], close_fds=True)
    for _ in range(20):
        time.sleep(0.5)
        windows = _weixin_windows()
        if windows:
            return windows[0][0]
    raise SendError("Could not bring up the WeChat window. Open WeChat and try again.")


class _Clipboard:
    """Put text on the clipboard and restore what was there before."""

    def __enter__(self):
        import win32clipboard
        self._cb = win32clipboard
        self._saved = None
        try:
            win32clipboard.OpenClipboard()
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                self._saved = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return self

    def set(self, text: str) -> None:
        for _ in range(5):
            try:
                self._cb.OpenClipboard()
                try:
                    self._cb.EmptyClipboard()
                    self._cb.SetClipboardData(self._cb.CF_UNICODETEXT, text)
                finally:
                    self._cb.CloseClipboard()
                return
            except Exception:  # noqa: BLE001 - clipboard busy, retry
                time.sleep(0.1)
        raise SendError("The clipboard is busy. Try again in a moment.")

    def __exit__(self, *exc):
        if self._saved is not None:
            try:
                self.set(self._saved)
            except SendError:
                pass


def type_message(search_name: str, text: str) -> None:
    """Open the chat called ``search_name`` in WeChat and send ``text``."""
    if not IS_WINDOWS:
        raise SendError("Sending only works on Windows with the WeChat app open.")
    from pywinauto.controls.hwndwrapper import HwndWrapper
    from pywinauto.keyboard import send_keys

    hwnd = _main_window()
    window = HwndWrapper(hwnd)
    if window.is_minimized():
        window.restore()
    window.set_focus()
    time.sleep(0.4)

    with _Clipboard() as clip:
        send_keys("{ESC}")
        send_keys("^f")
        time.sleep(0.5)
        clip.set(search_name)
        send_keys("^a^v")
        time.sleep(1.6)  # let search results load
        send_keys("{ENTER}")
        time.sleep(1.0)
        clip.set(text)
        send_keys("^a^v")  # replace any unsent draft so only `text` goes out
        time.sleep(0.4)
        send_keys("{ENTER}")
        time.sleep(0.3)
