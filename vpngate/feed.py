"""Discover VPNGate relays.

Two sources, joined on IP:

* CSV  (https://www.vpngate.net/api/iphone/) - everything except the
  SoftEther port: country, score, ping, speed, sessions, the .ovpn payload.
* HTML (https://www.vpngate.net/en/) - the host table, the only place the
  SoftEther TCP port (`TCP: 443`) is published.

The CSV is dirty: a `*vpn_servers` marker line, a `#`-prefixed header, a
trailing `*`, quoted operators with commas, and `Ping` that is sometimes the
literal "-". All of that is handled here, once.

Reference: reference/hoang-rio/vpn-gate-openvpn-udp/vpngate.py (MIT) does the
same join; this is a stdlib reimplementation.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import config
from .state import Log, Store

CSV_URL = "https://www.vpngate.net/api/iphone/"
CSV_MIRROR_URL = (
    "https://cdn.jsdelivr.net/gh/GeorgeXie2333/vpngate-list-mirror@latest/data/vpngate.csv"
)
HTML_URL = "https://www.vpngate.net/en/"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) vpngate-autoconnect/0.1"
CACHE_FILE = "feed-cache.json"
FALLBACK_PORT = 443

_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_TCP_RE = re.compile(r"TCP:\s*(\d{1,5})", re.I)
_IP_RE = re.compile(r"ip=(\d{1,3}(?:\.\d{1,3}){3})")


class FeedError(RuntimeError):
    """Neither the live feed nor the cache could produce a server list."""


@dataclass
class Server:
    hostname: str
    ip: str
    country_long: str
    country_short: str
    score: int = 0
    ping: int | None = None
    speed_bps: int = 0
    sessions: int = 0
    uptime_s: int = 0
    total_users: int = 0
    total_traffic: int = 0
    log_type: str = ""
    operator: str = ""
    message: str = ""
    ovpn_b64: str = ""
    se_port: int | None = None
    se_udp: bool = False
    latency_ms: float | None = None  # measured by probe.py

    @property
    def speed_mbps(self) -> float:
        return self.speed_bps / 1_000_000

    @property
    def endpoint(self) -> str:
        return f"{self.ip}:{self.se_port}"

    @property
    def port_known(self) -> bool:
        return self.se_port is not None

    def label(self) -> str:
        return f"{self.ip}:{self.se_port or '?'} {self.country_short}"

    def to_dict(self) -> dict:
        data = {}
        for key, value in self.__dict__.items():
            data[key] = value
        data.pop("ovpn_b64", None)  # 1 MB of base64 per row: never cached
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Server":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class Discovery:
    servers: list[Server]
    fetched_at: float
    source: str  # "live" | "cache"
    warnings: list[str] = field(default_factory=list)

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.fetched_at)

    def countries(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for server in self.servers:
            counts[server.country_short] = counts.get(server.country_short, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


def _int(value: str, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _ping(value: str) -> int | None:
    """VPNGate historically writes "-" when it has no measurement."""
    text = str(value).strip()
    if not text or text == "-":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def parse_csv(text: str) -> list[Server]:
    """Parse the VPNGate CSV. Tolerates the markers, the end line, junk rows."""
    servers: list[Server] = []
    header: list[str] | None = None
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    for row in reader:
        if not row or all(not cell.strip() for cell in row):
            continue
        first = row[0].strip()
        if first.startswith("*"):
            if first == "*vpn_servers":
                continue
            break  # "*" terminator
        if first.startswith("#"):
            header = [cell.lstrip("#").strip() for cell in row]
            continue
        if header is None:
            continue
        record = dict(zip(header, row))
        ip = record.get("IP", "").strip()
        if not ip or not _IP_RE_LIKE.match(ip):
            continue
        servers.append(
            Server(
                hostname=record.get("HostName", "").strip(),
                ip=ip,
                country_long=record.get("CountryLong", "").strip(),
                country_short=record.get("CountryShort", "").strip(),
                score=_int(record.get("Score")),
                ping=_ping(record.get("Ping", "")),
                speed_bps=_int(record.get("Speed")),
                sessions=_int(record.get("NumVpnSessions")),
                uptime_s=_int(record.get("Uptime")),
                total_users=_int(record.get("TotalUsers")),
                total_traffic=_int(record.get("TotalTraffic")),
                log_type=record.get("LogType", "").strip(),
                operator=record.get("Operator", "").strip(),
                message=record.get("Message", "").strip(),
                ovpn_b64=record.get("OpenVPN_ConfigData_Base64", "").strip(),
            )
        )
    return servers


_IP_RE_LIKE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


@dataclass(frozen=True)
class PortInfo:
    port: int
    udp: bool


def parse_html_ports(html: str) -> dict[str, PortInfo]:
    """Map server IP -> SoftEther listener from the HTML host table.

    Each row that offers SoftEther has a cell anchored on
    ``howto_softether.aspx`` followed by ``TCP: 443`` and optionally
    ``UDP: Supported``. The row also carries the OpenVPN link with its own
    ``tcp=`` parameter, so the TCP port is read only from the SoftEther cell.
    """
    ports: dict[str, PortInfo] = {}
    for row_match in _ROW_RE.finditer(html):
        row = row_match.group(1)
        ip_match = _IP_RE.search(row)
        if not ip_match:
            continue
        ip = ip_match.group(1)
        for cell in _CELL_RE.findall(row):
            if "howto_softether.aspx" not in cell:
                continue
            tcp = _TCP_RE.search(cell)
            if not tcp:
                continue
            ports[ip] = PortInfo(
                port=int(tcp.group(1)),
                udp="UDP: Supported" in cell,
            )
            break
    return ports


def fetch_text(url: str, timeout: float = 20.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read()
    return data.decode("utf-8", errors="replace")


def join_ports(servers: list[Server], ports: dict[str, PortInfo]) -> list[str]:
    """Attach SoftEther ports; returns warnings for the caller to surface."""
    warnings: list[str] = []
    if not ports:
        warnings.append(
            f"HTML host table unavailable: assuming SoftEther port {FALLBACK_PORT} for all nodes"
        )
        for server in servers:
            server.se_port = FALLBACK_PORT
        return warnings

    supported = 0
    for server in servers:
        info = ports.get(server.ip)
        if info is None:
            # No SoftEther cell for this row: node does not offer SSL-VPN.
            server.se_port = None
            continue
        server.se_port = info.port
        server.se_udp = info.udp
        supported += 1

    if supported == 0:
        warnings.append(
            "HTML host table had no SoftEther rows: assuming port "
            f"{FALLBACK_PORT} for all nodes"
        )
        for server in servers:
            server.se_port = FALLBACK_PORT
    return warnings


def discover(
    settings: config.Settings | None = None,
    *,
    force: bool = False,
    store: Store | None = None,
    log: Log | None = None,
    timeout: float | None = None,
) -> Discovery:
    """Return the joined server list, from cache when it is fresh enough."""
    settings = settings or config.load()
    store = store or Store()
    log = log or Log(store)
    timeout = timeout or settings.request_timeout

    cached = _load_cache(store)
    if cached and not force and cached.age <= settings.feed_ttl:
        log.info(f"feed: cache hit, {len(cached.servers)} nodes, age {cached.age:.0f}s")
        cached.source = "cache"
        return cached

    warnings: list[str] = []
    csv_text = ""
    for url in (CSV_URL, CSV_MIRROR_URL):
        try:
            csv_text = fetch_text(url, timeout=timeout)
            log.info(f"feed: fetched {url} ({len(csv_text)} bytes)")
            break
        except (urllib.error.URLError, OSError, ValueError) as exc:
            warnings.append(f"CSV source failed: {url} ({exc})")
            log.warn(warnings[-1])
    if not csv_text:
        if cached:
            cached.warnings.append("live feed unreachable: serving stale cache")
            cached.source = "cache"
            return cached
        raise FeedError("; ".join(warnings) or "no CSV source reachable")

    servers = parse_csv(csv_text)
    if not servers:
        if cached:
            cached.warnings.append("parsed feed was empty: serving stale cache")
            cached.source = "cache"
            return cached
        raise FeedError("feed parsed to zero servers")

    try:
        html = fetch_text(HTML_URL, timeout=timeout)
        ports = parse_html_ports(html)
        log.info(f"feed: HTML gave SoftEther ports for {len(ports)} nodes")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        warnings.append(f"HTML host table failed: {exc}")
        log.warn(warnings[-1])
        ports = {}

    warnings.extend(join_ports(servers, ports))

    discovery = Discovery(
        servers=servers,
        fetched_at=time.time(),
        source="live",
        warnings=warnings,
    )
    _save_cache(store, discovery, log)
    return discovery


def cached(store: Store) -> Discovery | None:
    """The last saved feed, without any network I/O (UI country lists)."""
    return _load_cache(store)


def _cache_path(store: Store):
    return store.root / CACHE_FILE


def _load_cache(store: Store) -> Discovery | None:
    try:
        raw = json.loads(_cache_path(store).read_text(encoding="utf-8"))
        servers = [Server.from_dict(item) for item in raw.get("servers", [])]
        fetched_at = float(raw.get("fetched_at", 0))
    except (OSError, ValueError, TypeError):
        return None
    if not servers or fetched_at <= 0:
        return None
    return Discovery(servers=servers, fetched_at=fetched_at, source="cache")


def _save_cache(store: Store, discovery: Discovery, log: Log) -> None:
    payload = {
        "fetched_at": discovery.fetched_at,
        "servers": [server.to_dict() for server in discovery.servers],
    }
    try:
        store.write(CACHE_FILE, payload)
    except OSError as exc:
        log.warn(f"feed: could not write cache ({exc})")
