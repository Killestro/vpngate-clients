"""Start VPnGate with Windows: one HKCU Run value, nothing else.

Per-user, so it needs no elevation and is invisible to other accounts. The
value points at the installed exe when frozen and at the source launcher
otherwise, always with ``--minimized`` so boot goes straight to the tray.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "VPnGate"


def command() -> str:
    """The exact command Windows should run at sign-in."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --minimized'
    exe = Path(sys.executable).resolve()
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.is_file():
        exe = pythonw
    launcher = Path(__file__).resolve().parent.parent / "packaging" / "vpngate_app.py"
    return f'"{exe}" "{launcher}" --minimized'


def _open(access: int):
    import winreg

    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access)


def is_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg

    try:
        with _open(winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
            return bool(value)
    except OSError:
        return False


def set_enabled(enabled: bool) -> tuple[bool, str]:
    """Add or remove the Run value. Returns (ok, one-line detail)."""
    if os.name != "nt":
        return False, "start with Windows is only available on Windows"
    import winreg

    try:
        with _open(winreg.KEY_READ | winreg.KEY_WRITE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command())
                return True, "VPnGate will start with Windows"
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "VPnGate will not start with Windows"
    except OSError as exc:
        return False, f"could not update the startup entry: {exc}"


def current_command() -> str:
    if os.name != "nt":
        return ""
    import winreg

    try:
        with _open(winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
            return str(value)
    except OSError:
        return ""
