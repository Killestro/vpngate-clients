"""Pretty terminal output: colour, ASCII panels, state badges, live status line.

Three rules keep this safe for the rest of the tool:

* stdlib only (project rule - no colorama, no rich);
* glyphs stay **ASCII**, so a legacy Windows console cannot mojibake them;
  only ANSI colour escapes are added, and those are switched off when the
  stream is not a terminal;
* everything is a plain string builder, so `--json` output never changes.

Colour is enabled for a TTY by default. `--color always|never` overrides it and
`NO_COLOR` / `TERM=dumb` switch it off as usual.
"""

from __future__ import annotations

import os
import re
import shutil
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*m")

_CODES = {
    "reset": "\x1b[0m",
    "bold": "\x1b[1m",
    "dim": "\x1b[2m",
    "italic": "\x1b[3m",
    "red": "\x1b[31m",
    "green": "\x1b[32m",
    "yellow": "\x1b[33m",
    "blue": "\x1b[34m",
    "magenta": "\x1b[35m",
    "cyan": "\x1b[36m",
    "gray": "\x1b[90m",
    "bright_red": "\x1b[91m",
    "bright_green": "\x1b[92m",
    "bright_yellow": "\x1b[93m",
    "bright_cyan": "\x1b[96m",
}

_enabled = True


# -- setup ---------------------------------------------------------------

def _enable_windows_vt() -> None:
    """Ask the Windows console for ANSI support (no-op elsewhere)."""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        for handle_id in (-11, -12):  # stdout, stderr
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except (AttributeError, OSError, ValueError):
        pass


def _is_tty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def is_interactive(stream=None) -> bool:
    return _is_tty(stream or sys.stdout)


def configure(mode: str = "auto", stream=None) -> bool:
    """Set colour on/off; returns whether it ended up enabled.

    `mode` is "auto" (TTY and no NO_COLOR), "always" or "never".
    """
    global _enabled
    stream = stream or sys.stdout
    if mode == "always":
        _enabled = True
    elif mode == "never":
        _enabled = False
    else:
        _enabled = (
            not os.environ.get("NO_COLOR")
            and os.environ.get("TERM", "").lower() != "dumb"
            and _is_tty(stream)
        )
    if _enabled:
        _enable_windows_vt()
    return _enabled


def color_enabled() -> bool:
    return _enabled


# -- primitives ----------------------------------------------------------

def vlen(text: str) -> int:
    """Visible width: length without ANSI escapes (assumes 1 cell per char)."""
    return len(ANSI.sub("", text))


def paint(text: str, *styles: str) -> str:
    if not _enabled or not styles:
        return text
    prefix = "".join(_CODES.get(style, "") for style in styles)
    return f"{prefix}{text}{_CODES['reset']}"


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - vlen(text))


def duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"


_BADGES = {
    "connected": ("green", "CONNECTED"),
    "watching": ("green", "WATCHING"),
    "verified": ("green", "VERIFIED"),
    "connecting": ("cyan", "CONNECTING"),
    "reconnecting": ("cyan", "RECONNECTING"),
    "degraded": ("yellow", "DEGRADED"),
    "unverified": ("yellow", "NOT VERIFIED"),
    "disconnected": ("bright_red", "DISCONNECTED"),
    "failed": ("bright_red", "FAILED"),
    "stale": ("yellow", "STALE"),
}


def badge(state: str) -> str:
    """`[ CONNECTED ]`-style status chip, colour-coded by state."""
    style, label = _BADGES.get(state.lower(), ("gray", state.upper()))
    return paint(f"[ {label} ]", style, "bold")


# -- blocks --------------------------------------------------------------

def banner(title: str, subtitle: str | None = None) -> str:
    lines = [title] + ([subtitle] if subtitle else [])
    width = max(58, *(vlen(line) for line in lines))
    top = "+" + "-" * (width + 2) + "+"
    out = [top, f"| {paint(pad(title, width), 'bold', 'cyan')} |"]
    if subtitle:
        out.append(f"| {paint(pad(subtitle, width), 'dim')} |")
    out.append(top)
    return "\n".join(out)


def panel(title: str, rows: list[str], *, footer: str | None = None) -> str:
    """Boxed block: one title line, aligned rows, optional footer text."""
    lines = [title, *rows] + ([footer] if footer else [])
    width = max(52, *(vlen(line) for line in lines))
    top = "+" + "-" * (width + 2) + "+"
    mid = "+" + "-" * (width + 2) + "+"

    out = [top, f"| {pad(title, width)} |", mid]
    for row in rows:
        out.append(f"| {pad(row, width)} |")
    if footer:
        out.append(mid)
        out.append(f"| {paint(pad(footer, width), 'dim')} |")
    out.append(top)
    return "\n".join(out)


def kv(label: str, value: str, width: int = 14) -> str:
    """`label        value` row for `panel`."""
    return f"{paint(label.ljust(width), 'dim')} {value}"


# -- log lines -----------------------------------------------------------

def step(message: str) -> str:
    return f"{paint('->', 'cyan')} {message}"


def ok(message: str) -> str:
    return f"{paint('[OK]', 'green')} {message}"


def warn(message: str) -> str:
    return f"{paint('[!!]', 'yellow')} {message}"


def fail(message: str) -> str:
    return f"{paint('[XX]', 'bright_red')} {message}"


def note(message: str) -> str:
    return f"   {paint(message, 'dim')}"


def hint(message: str) -> str:
    return paint(message, "dim")


# -- live status line ----------------------------------------------------

class StatusLine:
    """One in-place footer line, redrawn as state changes.

    Off a TTY it does nothing, so redirected `--watch` logs stay clean text.
    `log()` clears the footer, prints the message, then restores the footer so
    events never scribble over the live status.
    """

    def __init__(self, stream=None) -> None:
        self.stream = stream or sys.stdout
        self.enabled = _is_tty(self.stream)
        self._shown = False
        self._last = ""

    def update(self, text: str) -> None:
        if not self.enabled:
            return
        width = max(20, shutil.get_terminal_size((100, 24)).columns - 1)
        if vlen(text) > width:
            text = ANSI.sub("", text)[:width]
        self.stream.write("\r\x1b[K" + text)
        self.stream.flush()
        self._shown = True
        self._last = text

    def log(self, text: str) -> None:
        if self.enabled and self._shown:
            self.stream.write("\r\x1b[K")
        print(text)
        if self.enabled and self._shown and self._last:
            self.stream.write(self._last + "\x1b[K")
            self.stream.flush()

    def close(self, final: str | None = None) -> None:
        if not self.enabled:
            return
        if self._shown:
            self.stream.write("\r\x1b[K")
            if final:
                self.stream.write(final + "\n")
            self.stream.flush()
        self._shown = False
        self._last = ""


def clear_screen(stream=None) -> None:
    stream = stream or sys.stdout
    if _is_tty(stream):
        stream.write("\x1b[2J\x1b[H")
        stream.flush()
