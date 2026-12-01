"""Local state: JSON store, feed cache, IP blacklist, log file, instance lock."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config


class Store:
    """Tiny JSON-file store rooted at .vpngate/."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else config.state_dir()
        self.root.mkdir(parents=True, exist_ok=True)

    def read(self, name: str, default=None):
        path = self.root / name
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def write(self, name: str, payload) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        tmp.replace(path)
        return path


SESSION_FILE = "session.json"
LOCK_FILE = "lock.json"


def pid_alive(pid) -> bool:
    """Is this PID still running? Never `os.kill` on Windows: it terminates."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return pid == os.getpid()
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            code = ctypes.c_ulong()
            try:
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class InstanceLock:
    """One connect/watch process at a time: they share one NIC and one account."""

    FILE = LOCK_FILE

    def __init__(self, store: Store | None = None) -> None:
        self.store = store or Store()

    def holder(self) -> dict | None:
        raw = self.store.read(self.FILE, None)
        if not isinstance(raw, dict):
            return None
        if not pid_alive(raw.get("pid")):
            self._unlink()
            return None
        return raw

    def acquire(self, purpose: str = "connect") -> bool:
        holder = self.holder()
        if holder is not None and int(holder.get("pid") or 0) != os.getpid():
            return False
        self.store.write(self.FILE, {
            "pid": os.getpid(),
            "purpose": purpose,
            "started_at": time.time(),
        })
        return True

    def release(self) -> None:
        raw = self.store.read(self.FILE, None)
        if isinstance(raw, dict) and int(raw.get("pid") or 0) == os.getpid():
            self._unlink()

    def _unlink(self) -> None:
        try:
            (self.store.root / self.FILE).unlink()
        except OSError:
            pass


def save_session(store: Store, payload: dict) -> Path:
    return store.write(SESSION_FILE, payload)


def load_session(store: Store) -> dict | None:
    raw = store.read(SESSION_FILE, None)
    return raw if isinstance(raw, dict) else None


def clear_session(store: Store) -> None:
    try:
        (store.root / SESSION_FILE).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


class Log:
    """Append-only structured log: timestamp, level, message."""

    def __init__(self, store: Store | None = None, echo: bool = False) -> None:
        self.store = store or Store()
        self.echo = echo
        self.path = self.store.root / "logs" / "vpngate.log"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _write(self, level: str, message: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {level:<5} {message}"
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        if self.echo:
            print(line)

    def info(self, message: str) -> None:
        self._write("INFO", message)

    def warn(self, message: str) -> None:
        self._write("WARN", message)

    def error(self, message: str) -> None:
        self._write("ERROR", message)


class Blacklist:
    """IPs that failed us recently, with an expiry (seconds since epoch)."""

    FILE = "blacklist.json"

    def __init__(self, store: Store | None = None, ttl: int = 900) -> None:
        self.store = store or Store()
        self.ttl = ttl
        self._entries: dict[str, dict] = self._load()

    def _load(self) -> dict[str, dict]:
        raw = self.store.read(self.FILE, {}) or {}
        now = time.time()
        return {
            ip: value
            for ip, value in raw.items()
            if isinstance(value, dict) and float(value.get("until", 0)) > now
        }

    def _save(self) -> None:
        self.store.write(self.FILE, self._entries)

    def __contains__(self, ip: str) -> bool:
        entry = self._entries.get(ip)
        if entry is None:
            return False
        if float(entry.get("until", 0)) <= time.time():
            self._entries.pop(ip, None)
            self._save()
            return False
        return True

    def add(self, ip: str, reason: str = "", ttl: int | None = None) -> None:
        self._entries[ip] = {
            "until": time.time() + (self.ttl if ttl is None else ttl),
            "reason": reason,
        }
        self._save()

    def remove(self, ip: str) -> None:
        if self._entries.pop(ip, None) is not None:
            self._save()

    def entries(self) -> dict[str, dict]:
        return {ip: dict(v) for ip, v in self._entries.items() if ip in self}
