"""Start CA Doc Sorter when the user logs in.

Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run value.
macOS  : ~/Library/LaunchAgents/in.cadocsorter.app.plist (RunAtLoad).
Only offered for the installed app (a frozen build), not when running from source.
"""
from __future__ import annotations

import plistlib
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = "CADocSorter"
PLIST = Path.home() / "Library" / "LaunchAgents" / "in.cadocsorter.app.plist"


def _command() -> list:
    return [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "casorter"]


def supported() -> bool:
    return sys.platform in ("win32", "darwin") and getattr(sys, "frozen", False)


def is_enabled() -> bool:
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, VALUE)
                return True
        except OSError:
            return False
    if sys.platform == "darwin":
        return PLIST.exists()
    return False


def set_enabled(on: bool) -> None:
    if sys.platform == "win32":
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                cmd = " ".join(f'"{c}"' for c in _command()) + " --background"
                winreg.SetValueEx(k, VALUE, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, VALUE)
                except FileNotFoundError:
                    pass
    elif sys.platform == "darwin":
        if on:
            PLIST.parent.mkdir(parents=True, exist_ok=True)
            with PLIST.open("wb") as f:
                plistlib.dump({
                    "Label": "in.cadocsorter.app",
                    "ProgramArguments": _command() + ["--background"],
                    "RunAtLoad": True,
                    "ProcessType": "Interactive",
                }, f)
        elif PLIST.exists():
            PLIST.unlink()
