"""Find which kind of input WeChat 4 accepts. Never presses Enter, never sends.

Run on Windows with WeChat open:  uv run python tools/diag_input.py
Screenshots go to %TEMP%\\wechat-diag. Each experiment tries to put the word
"filehelper" into WeChat's search box. Look at the screenshots to see which one worked.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from wechat_claude.sender import _bring_to_front, _main_window, describe_windows  # noqa: E402

OUT = os.path.join(os.environ.get("TEMP", "."), "wechat-diag")
os.makedirs(OUT, exist_ok=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

# ---- SendInput -------------------------------------------------------------
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def send_inputs(items: list[INPUT]) -> int:
    arr = (INPUT * len(items))(*items)
    n = user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
    if n != len(items):
        print("  SendInput inserted", n, "of", len(items), "error", ctypes.get_last_error())
    return n


def key(vk=0, scan=0, up=False, unicode=False) -> INPUT:
    flags = (0x2 if up else 0) | (0x4 if unicode else 0) | (0x8 if scan and not unicode else 0)
    i = INPUT(type=1)
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def type_unicode(text: str) -> None:
    items = []
    for ch in text:
        items += [key(scan=ord(ch), unicode=True), key(scan=ord(ch), unicode=True, up=True)]
    send_inputs(items)


def ctrl_combo_scancode(letter_scan: int) -> None:
    send_inputs([key(scan=0x1D), key(scan=letter_scan), key(scan=letter_scan, up=True),
                 key(scan=0x1D, up=True)])


def click(x: int, y: int) -> None:
    user32.SetCursorPos(x, y)
    m_down, m_up = INPUT(type=0), INPUT(type=0)
    m_down.u.mi = MOUSEINPUT(0, 0, 0, 0x2, 0, 0)
    m_up.u.mi = MOUSEINPUT(0, 0, 0, 0x4, 0, 0)
    send_inputs([m_down, m_up])


def clear_search_by_vk() -> None:
    # Ctrl+A, Delete using virtual keys (only inside the search box).
    send_inputs([key(0x11), key(0x41), key(0x41, up=True), key(0x11, up=True),
                 key(0x2E), key(0x2E, up=True)])


def snap(hwnd: int, label: str) -> None:
    from PIL import ImageGrab
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True).save(
        os.path.join(OUT, f"{label}.png"))


def uia_report(hwnd: int) -> None:
    try:
        from pywinauto import Desktop
        win = Desktop(backend="uia").window(handle=hwnd)
        items = win.descendants()
        print(f"  UIA sees {len(items)} elements")
        for el in items[:40]:
            info = el.element_info
            print(f"   - {info.control_type:12} name={info.name[:30]!r} rect={info.rectangle}")
    except Exception as exc:  # noqa: BLE001
        print("  UIA failed:", exc)


def main() -> None:
    for w in describe_windows():
        print("window:", w)
    hwnd = _main_window()
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    print("rect:", (r.left, r.top, r.right, r.bottom))
    print("injected-input check: user32.GetSystemMetrics(SM_REMOTESESSION)=",
          user32.GetSystemMetrics(0x1000))

    print("\n[UIA] accessibility tree")
    uia_report(hwnd)

    experiments = [
        ("A-vk-ctrlf", lambda: (send_inputs([key(0x11), key(0x46), key(0x46, up=True),
                                             key(0x11, up=True)]), time.sleep(0.6),
                                type_unicode("filehelper"))),
        ("B-scancode-ctrlf", lambda: (ctrl_combo_scancode(0x21), time.sleep(0.6),
                                      type_unicode("filehelper"))),
        # The search box sits at the top of the chat list, about 160 px from the
        # left edge and 40 px from the top in WeChat 4 (scaled by DPI).
        ("C-click-search", lambda: (click(r.left + int(160 * dpi()), r.top + int(40 * dpi())),
                                    time.sleep(0.6), type_unicode("filehelper"))),
    ]
    for label, action in experiments:
        print(f"\n[{label}]")
        _bring_to_front(hwnd)
        time.sleep(0.4)
        action()
        time.sleep(1.2)
        snap(hwnd, label)
        print("  foreground is WeChat:", user32.GetForegroundWindow() == hwnd)
        clear_search_by_vk()
        time.sleep(0.3)
        # Leave the search box without Esc (Esc hides WeChat 4): click the title bar.
        click(r.left + (r.right - r.left) // 2, r.top + int(8 * dpi()))
        time.sleep(0.5)
    print("\nScreenshots in", OUT)


def dpi() -> float:
    try:
        return user32.GetDpiForWindow(_main_window()) / 96.0
    except Exception:  # noqa: BLE001
        return 1.0


if __name__ == "__main__":
    ctypes.windll.user32.SetProcessDPIAware()
    main()
