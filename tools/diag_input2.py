"""Second diagnostic. Never touches WeChat's message box, never sends.

1. Does synthetic input work at all from here? Types into a fresh Notepad window.
2. Does WeChat expose its UI to accessibility once a screen reader is flagged?
   (Qt turns its accessibility tree on when Windows says a screen reader is active.)
   The flag is restored afterwards.

Run: uv run python tools/diag_input2.py
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tools.diag_input import _main_window, type_unicode, user32  # noqa: E402

SPI_GETSCREENREADER, SPI_SETSCREENREADER = 0x0046, 0x0047


def notepad_test() -> None:
    print("[1] Notepad injection test")
    proc = subprocess.Popen(["notepad.exe"])
    time.sleep(2.0)
    try:
        from pywinauto import Application
        app = Application(backend="uia").connect(process=proc.pid, timeout=10)
        win = app.top_window()
        win.set_focus()
        time.sleep(0.5)
        type_unicode("injection-ok")
        time.sleep(0.8)
        text = ""
        for el in win.descendants():
            if el.element_info.control_type in ("Document", "Edit"):
                try:
                    text = el.window_text() or el.iface_value.CurrentValue
                except Exception:  # noqa: BLE001
                    text = el.window_text()
                if text:
                    break
        print("  Notepad received:", repr(text))
    except Exception as exc:  # noqa: BLE001
        print("  Notepad test error:", exc)
    finally:
        # Close without saving.
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/F"], capture_output=True)


def uia_count(hwnd: int) -> list:
    from pywinauto import Desktop
    win = Desktop(backend="uia").window(handle=hwnd)
    return win.descendants()


def screen_reader_test() -> None:
    print("\n[2] WeChat accessibility with the screen-reader flag")
    hwnd = _main_window()
    before = ctypes.c_int()
    user32.SystemParametersInfoW(SPI_GETSCREENREADER, 0, ctypes.byref(before), 0)
    print("  screen reader flag before:", bool(before.value))
    print("  UIA elements before:", len(uia_count(hwnd)))
    try:
        user32.SystemParametersInfoW(SPI_SETSCREENREADER, 1, None, 0x2)  # SPIF_SENDCHANGE
        time.sleep(2.0)
        items = uia_count(hwnd)
        print("  UIA elements with flag on:", len(items))
        types: dict[str, int] = {}
        for el in items:
            t = el.element_info.control_type
            types[t] = types.get(t, 0) + 1
        print("  element types:", types)
        for el in items:
            info = el.element_info
            if info.control_type == "Edit":
                print(f"  Edit: name={info.name!r} rect={info.rectangle}")
    finally:
        user32.SystemParametersInfoW(SPI_SETSCREENREADER, before.value, None, 0x2)
        print("  screen reader flag restored to:", bool(before.value))


if __name__ == "__main__":
    notepad_test()
    screen_reader_test()
