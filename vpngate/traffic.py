"""Per-interface byte counters and rate maths for the UI (stdlib only).

The desktop window shows live tunnel traffic the way OpenVPN's clients do: a
current download/upload rate plus a rolling graph. Windows keeps those numbers
behind ``iphlpapi!GetIfTable``; reading them through ctypes costs microseconds,
so the UI can sample once a second without spawning a process per tick. A
PowerShell fallback covers the case where the legacy table cannot be read.

Nothing here is Windows-only at import time: everywhere else ``read_counters``
returns ``None`` and the UI says the counters are unavailable.
"""

from __future__ import annotations

import ctypes
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field

from . import netutil

MAX_INTERFACE_NAME_LEN = 256
MAXLEN_PHYSADDR = 8
MAXLEN_IFDESCR = 256
ERROR_INSUFFICIENT_BUFFER = 122
# MIB_IFROW.dwOperStatus uses INTERNAL_IF_OPER_STATUS: measured on Windows 11,
# a live adapter reports 5 (media connected) and an idle one 0.
IF_OPER_STATUS_UP = 5
ALIAS_TTL = 300.0


class MIB_IFROW(ctypes.Structure):
    """Legacy per-interface row: 32-bit octet counters, name and description."""

    _fields_ = [
        ("wszName", ctypes.c_wchar * MAX_INTERFACE_NAME_LEN),
        ("dwIndex", ctypes.c_ulong),
        ("dwType", ctypes.c_ulong),
        ("dwMtu", ctypes.c_ulong),
        ("dwSpeed", ctypes.c_ulong),
        ("dwPhysAddrLen", ctypes.c_ulong),
        ("bPhysAddr", ctypes.c_ubyte * MAXLEN_PHYSADDR),
        ("dwAdminStatus", ctypes.c_ulong),
        ("dwOperStatus", ctypes.c_ulong),
        ("dwLastChange", ctypes.c_ulong),
        ("dwInOctets", ctypes.c_ulong),
        ("dwInUcastPkts", ctypes.c_ulong),
        ("dwInNUcastPkts", ctypes.c_ulong),
        ("dwInDiscards", ctypes.c_ulong),
        ("dwInErrors", ctypes.c_ulong),
        ("dwInUnknownProtos", ctypes.c_ulong),
        ("dwOutOctets", ctypes.c_ulong),
        ("dwOutUcastPkts", ctypes.c_ulong),
        ("dwOutNUcastPkts", ctypes.c_ulong),
        ("dwOutDiscards", ctypes.c_ulong),
        ("dwOutErrors", ctypes.c_ulong),
        ("dwOutQLen", ctypes.c_ulong),
        ("dwDescrLen", ctypes.c_ulong),
        ("bDescr", ctypes.c_ubyte * MAXLEN_IFDESCR),
    ]


@dataclass(frozen=True)
class Interface:
    """One table row, flattened. `name` is a device path, `descr` is readable."""

    name: str
    descr: str
    index: int
    rx_bytes: int
    tx_bytes: int
    up: bool
    speed_bps: int


_ALIAS_CACHE: dict[str, int] | None = None
_ALIAS_STAMP = 0.0


def _alias_map() -> dict[str, int]:
    """Friendly adapter name -> interface index, cached for ALIAS_TTL.

    GetIfTable names interfaces ``\\DEVICE\\TCPIP\\{GUID}``, so the friendly
    name (``VPN - VPN Client``) has to come from Get-NetAdapter. One spawn per
    five minutes, not per sample; failures are cached too, so an unavailable
    PowerShell never turns into a spawn every second.
    """
    global _ALIAS_CACHE, _ALIAS_STAMP
    now = time.time()
    if _ALIAS_CACHE is not None and now - _ALIAS_STAMP < ALIAS_TTL:
        return _ALIAS_CACHE
    mapping: dict[str, int] = {}
    for record in netutil.ps_json(
        "Get-NetAdapter -ErrorAction SilentlyContinue "
        "| Select-Object Name,InterfaceIndex | ConvertTo-Json -Compress",
        timeout=20.0,
    ):
        name = str(record.get("Name", "")).strip()
        try:
            index = int(record.get("InterfaceIndex") or 0)
        except (TypeError, ValueError):
            continue
        if name and index:
            mapping[name] = index
    _ALIAS_CACHE = mapping
    _ALIAS_STAMP = now
    return mapping


def _fold(text: str) -> str:
    """Lower-case letters and digits only, so 'Wi-Fi' can find 'WiFi 6E'."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def best_alias(names, wanted: str | None) -> str | None:
    """Strongest match of a wanted adapter name among known aliases.

    Plain substring matching is too eager here ('VPN' is inside 'OpenVPN
    Connect DCO Adapter'), so equality and prefix matches are ranked first.
    """
    if not wanted:
        return None
    names = list(names)
    wanted_text = wanted.strip().lower()
    if not wanted_text:
        return None
    for name in names:
        if name.lower() == wanted_text:
            return name
    for name in names:
        if name.lower().startswith(wanted_text):
            return name
    for name in names:
        if wanted_text.startswith(name.lower()):
            return name
    for name in names:
        if wanted_text in name.lower():
            return name
    return None


def _resolve_index(alias: str) -> int | None:
    mapping = _alias_map()
    if alias in mapping:
        return mapping[alias]
    matched = best_alias(mapping.keys(), alias)
    return mapping[matched] if matched else None


@dataclass(frozen=True)
class Counters:
    rx_bytes: int
    tx_bytes: int


def _if_table() -> list[Interface]:
    """Every interface in iphlpapi's legacy table. Empty off Windows."""
    if os.name != "nt":
        return []
    try:
        iphlpapi = ctypes.windll.iphlpapi  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return []

    size = ctypes.c_ulong(0)
    rc = iphlpapi.GetIfTable(None, ctypes.byref(size), True)
    if rc != ERROR_INSUFFICIENT_BUFFER or size.value <= 0:
        return []

    buffer = ctypes.create_string_buffer(size.value)
    rc = iphlpapi.GetIfTable(
        ctypes.cast(buffer, ctypes.c_void_p), ctypes.byref(size), True
    )
    if rc != 0:
        return []

    count = ctypes.c_ulong.from_buffer(buffer, 0).value
    entry_size = ctypes.sizeof(MIB_IFROW)
    rows: list[Interface] = []
    for index in range(count):
        offset = 4 + index * entry_size  # DWORD count, then MIB_IFROW[count]
        if offset + entry_size > size.value:
            break
        row = MIB_IFROW.from_buffer(buffer, offset)
        descr_len = min(int(row.dwDescrLen), MAXLEN_IFDESCR)
        description = bytes(row.bDescr[:descr_len]).decode("mbcs", errors="replace")
        rows.append(
            Interface(
                name=row.wszName,
                descr=description,
                index=int(row.dwIndex),
                rx_bytes=int(row.dwInOctets),
                tx_bytes=int(row.dwOutOctets),
                up=int(row.dwOperStatus) == IF_OPER_STATUS_UP,
                speed_bps=int(row.dwSpeed),
            )
        )
    return rows


def _ps_table() -> list[Interface]:
    """Fallback: Get-NetAdapterStatistics as JSON (one process, ~0.5 s)."""
    records = netutil.ps_json(
        "Get-NetAdapterStatistics -ErrorAction SilentlyContinue "
        "| Select-Object Name,ReceivedBytes,SentBytes | ConvertTo-Json -Compress",
        timeout=20.0,
    )
    rows: list[Interface] = []
    for record in records:
        name = str(record.get("Name", "")).strip()
        if not name:
            continue
        try:
            rx = int(record.get("ReceivedBytes") or 0)
            tx = int(record.get("SentBytes") or 0)
        except (TypeError, ValueError):
            continue
        rows.append(
            Interface(
                name=name,
                descr=name,
                index=0,
                rx_bytes=rx,
                tx_bytes=tx,
                up=True,
                speed_bps=0,
            )
        )
    return rows


def interfaces() -> list[Interface]:
    return _if_table() or _ps_table()


def _matches(candidate: str, wanted: str) -> bool:
    """Same loose rule the rest of the tool uses ('VPN' ~ 'VPN - VPN Client')."""
    return netutil.alias_matches(candidate, wanted)


def read_counters(alias: str | None) -> Counters | None:
    """Total bytes in/out for one adapter, by interface index then by name."""
    if not alias:
        return None
    rows = interfaces()
    if not rows:
        return None
    index = _resolve_index(alias)
    if index is not None:
        for row in rows:
            if row.index == index:
                return Counters(rx_bytes=row.rx_bytes, tx_bytes=row.tx_bytes)
    # No PowerShell: match the description, which is readable in the table
    # (SoftEther's NIC reads 'VPN Client Adapter - VPN').
    for wanted in (alias, *( [alias.split(" - ")[0]] if " - " in alias else [] )):
        folded = _fold(wanted)
        if not folded:
            continue
        for row in rows:
            if folded in _fold(row.descr):
                return Counters(rx_bytes=row.rx_bytes, tx_bytes=row.tx_bytes)
    return None


def alias_for(preferred: str | None, fallbacks: list[str] | None = None) -> str | None:
    """Pick a friendly adapter name to chart: preferred, else the first fallback."""
    mapping = _alias_map()
    for wanted in [preferred, *(fallbacks or [])]:
        if wanted in mapping:
            return str(wanted)
        matched = best_alias(mapping.keys(), wanted)
        if matched:
            return matched
    return preferred


@dataclass
class Sample:
    """One UI frame: instant rates, session totals and the graph series."""

    rx_bps: float = 0.0
    tx_bps: float = 0.0
    rx_total: int = 0
    tx_total: int = 0
    rx_series: list[float] = field(default_factory=list)
    tx_series: list[float] = field(default_factory=list)
    interface: str | None = None
    available: bool = False


class RateMeter:
    """Turn two byte-counter samples into bit rates, totals and a history."""

    def __init__(self, history: int = 90) -> None:
        self._last: tuple[float, int, int] | None = None
        self._totals = [0, 0]
        self._rx: deque[float] = deque(maxlen=history)
        self._tx: deque[float] = deque(maxlen=history)
        self.interface: str | None = None

    def reset(self, interface: str | None = None) -> None:
        self._last = None
        self._totals = [0, 0]
        self._rx.clear()
        self._tx.clear()
        self.interface = interface

    def update(
        self,
        counters: Counters | None,
        now: float | None = None,
        interface: str | None = None,
    ) -> Sample:
        now = time.time() if now is None else now
        if interface is not None and interface != self.interface:
            self.reset(interface)
        if counters is None:
            self._rx.append(0.0)
            self._tx.append(0.0)
            return self._sample(available=False)
        if self.interface is None:
            self.interface = interface

        rx_bps = tx_bps = 0.0
        if self._last is not None:
            elapsed = max(1e-3, now - self._last[0])
            delta_rx = counters.rx_bytes - self._last[1]
            delta_tx = counters.tx_bytes - self._last[2]
            # A restarted adapter or a 32-bit counter wrap resets the window.
            if delta_rx < 0 or delta_tx < 0:
                delta_rx = delta_tx = 0
            else:
                self._totals[0] += delta_rx
                self._totals[1] += delta_tx
            rx_bps = delta_rx * 8.0 / elapsed
            tx_bps = delta_tx * 8.0 / elapsed
        self._last = (now, counters.rx_bytes, counters.tx_bytes)
        self._rx.append(rx_bps)
        self._tx.append(tx_bps)
        return self._sample(available=True)

    def _sample(self, *, available: bool) -> Sample:
        rx = self._rx[-1] if self._rx else 0.0
        tx = self._tx[-1] if self._tx else 0.0
        return Sample(
            rx_bps=rx,
            tx_bps=tx,
            rx_total=self._totals[0],
            tx_total=self._totals[1],
            rx_series=list(self._rx),
            tx_series=list(self._tx),
            interface=self.interface,
            available=available,
        )
