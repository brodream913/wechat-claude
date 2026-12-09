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


def describe_windows() -> list[dict]:
    """Diagnostics: WeChat's visible windows, biggest first."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    out = []
    for hwnd, area in _weixin_windows():
        title = ctypes.create_unicode_buffer(256)
        cls = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, 256)
        user32.GetClassNameW(hwnd, cls, 256)
        out.append({"hwnd": hwnd, "area": area, "title": title.value, "class": cls.value})
    return out


def _bring_to_front(hwnd: int) -> None:
    """Make WeChat the foreground window, or fail before any key is pressed."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wt.HWND

    def pid_of(h) -> int:
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        return pid.value

    target_pid = pid_of(hwnd)

    def wechat_in_front() -> bool:
        # Esc can hide WeChat 4's main window while it stays "foreground",
        # so it must also be visible and not minimised.
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return False
        fg = user32.GetForegroundWindow()
        # WeChat's search results can be a popup of their own, which is fine.
        return bool(fg) and (fg == hwnd or pid_of(fg) == target_pid)

    if wechat_in_front():
        return
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    elif not user32.IsWindowVisible(hwnd):
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
    for attempt in range(4):
        if wechat_in_front():
            return
        if attempt == 0:
            user32.SetForegroundWindow(hwnd)
        elif attempt == 1:
            # Windows only lets a process take the foreground right after input;
            # a harmless Alt tap counts as input.
            user32.keybd_event(0x12, 0, 0, 0)
            user32.keybd_event(0x12, 0, 2, 0)
            user32.SetForegroundWindow(hwnd)
        else:
            fg = user32.GetForegroundWindow()
            fg_thread = user32.GetWindowThreadProcessId(fg, None)
            me = kernel32.GetCurrentThreadId()
            user32.AttachThreadInput(me, fg_thread, True)
            try:
                user32.BringWindowToTop(hwnd)
                user32.ShowWindow(hwnd, 5)  # SW_SHOW
                user32.SetForegroundWindow(hwnd)
            finally:
                user32.AttachThreadInput(me, fg_thread, False)
        time.sleep(0.3)
    if not wechat_in_front():
        raise SendError("Windows would not bring WeChat to the front, so nothing was typed. "
                        "Click on the WeChat window once and try again.")


def _snap(hwnd: int, label: str) -> None:
    folder = os.environ.get("WECHAT_CLAUDE_DEBUG_DIR")
    if not folder:
        return
    try:
        from PIL import ImageGrab
        user32 = ctypes.WinDLL("user32")
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        os.makedirs(folder, exist_ok=True)
        ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom), all_screens=True) \
            .save(os.path.join(folder, f"{time.strftime('%H%M%S')}-{label}.png"))
    except Exception:  # noqa: BLE001 - diagnostics only
        pass


def type_message(search_name: str, text: str, dry_run: bool = False) -> None:
    """Open the chat called ``search_name`` in WeChat and send ``text``.

    With dry_run, everything happens except the final Enter, and the typed text is
    cleared again.
    """
    if not IS_WINDOWS:
        raise SendError("Sending only works on Windows with the WeChat app open.")
    from pywinauto.keyboard import send_keys

    hwnd = _main_window()
    _bring_to_front(hwnd)
    time.sleep(0.3)
    _snap(hwnd, "1-front")

    def keys(seq: str) -> None:
        # Re-check before every keystroke batch so nothing lands in another app.
        _bring_to_front(hwnd)
        send_keys(seq)

    with _Clipboard() as clip:
        # No Esc here: in WeChat 4 it hides the main window.
        keys("^f")
        time.sleep(0.6)
        clip.set(search_name)
        keys("^a^v")
        time.sleep(1.8)  # let search results load
        _snap(hwnd, "2-search")
        keys("{ENTER}")
        time.sleep(1.2)
        _snap(hwnd, "3-chat")
        clip.set(text)
        keys("^a^v")  # replace any unsent draft so only `text` goes out
        time.sleep(0.5)
        _snap(hwnd, "4-typed")
        if dry_run:
            keys("^a{DEL}")
            return
        keys("{ENTER}")
        time.sleep(0.5)
        _snap(hwnd, "5-sent")
