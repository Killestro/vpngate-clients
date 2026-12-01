"""M6: DNS and IPv6 leak check - measured, never assumed.

Two facts decide whether traffic really leaves through the relay:

* **DNS** - the adapter that carries the IPv4 default route should supply the
  resolvers. SoftEther pushes DNS on connect, so an empty resolver list on the
  tunnel adapter means the OS is falling back to the physical adapter's DNS.
* **IPv6** - SoftEther 4.44 does not push IPv6, and this machine's Wi-Fi keeps a
  global IPv6 address during a session, so any successful IPv6 egress is a
  confirmed bypass of the tunnel.

The check asks public endpoints (IPv6-only hosts, so the answer cannot come from
IPv4) and, for DNS, sends a real UDP query to each resolver and records whether
it answered. Blocking IPv6 is opt-in (`--block-ipv6`): it changes adapter
bindings, needs elevation, and is recorded so `disconnect` puts it back.
"""

from __future__ import annotations

import ipaddress
import random
import socket
import struct
import subprocess
import time
from dataclasses import dataclass, field

from . import config, netutil
from .state import Log

IPV6_EGRESS_URLS = [
    "https://api6.ipify.org",
    "https://ipv6.icanhazip.com",
]
DNS_TEST_NAME = "www.vpngate.net"
IPV6_COMPONENT = "ms_tcpip6"


class LeakError(RuntimeError):
    """A leak check or a mitigation could not be carried out."""


@dataclass
class DnsAnswer:
    server: str
    adapter: str = ""
    answered: bool = False
    ms: float | None = None
    ips: list[str] = field(default_factory=list)


@dataclass
class LeakReport:
    connected: bool
    nic_name: str
    adapter_ip: str | None = None
    default_route: str | None = None
    vpn_dns: list[str] = field(default_factory=list)
    physical_dns: dict[str, list[str]] = field(default_factory=dict)
    dns_answers: list[DnsAnswer] = field(default_factory=list)
    ipv6_global: list[tuple[str, str]] = field(default_factory=list)
    ipv6_egress: str | None = None
    ipv6_egress_url: str | None = None
    ipv6_blocked: list[str] = field(default_factory=list)

    @property
    def dns_leak(self) -> bool:
        """The tunnel pushed no resolver, so the ISP's resolver is used."""
        if not self.connected:
            return False
        return not self.vpn_dns

    @property
    def ipv6_leak(self) -> bool:
        """IPv6 egress answered: that traffic did not cross the IPv4 tunnel."""
        return self.connected and bool(self.ipv6_egress)

    @property
    def isp_dns_answered(self) -> list[str]:
        """Physical resolvers that replied while the tunnel was up."""
        return [answer.server for answer in self.dns_answers if answer.answered and answer.adapter != self.nic_name]

    @property
    def ok(self) -> bool:
        return not self.dns_leak and not self.ipv6_leak

    def to_dict(self) -> dict:
        return {
            "connected": self.connected,
            "ok": self.ok,
            "dns_leak": self.dns_leak,
            "ipv6_leak": self.ipv6_leak,
            "nic": self.nic_name,
            "adapter_ip": self.adapter_ip,
            "default_route": self.default_route,
            "vpn_dns": self.vpn_dns,
            "physical_dns": self.physical_dns,
            "dns_answers": [
                {
                    "server": a.server,
                    "adapter": a.adapter,
                    "answered": a.answered,
                    "ms": a.ms,
                    "ips": a.ips,
                }
                for a in self.dns_answers
            ],
            "isp_dns_answered": self.isp_dns_answered,
            "ipv6_global": [{"alias": alias, "address": address} for alias, address in self.ipv6_global],
            "ipv6_egress": self.ipv6_egress,
            "ipv6_egress_url": self.ipv6_egress_url,
            "ipv6_blocked": self.ipv6_blocked,
        }


# -- OS facts --------------------------------------------------------------


def dns_by_adapter(*, timeout: float = 15.0) -> dict[str, list[str]]:
    """IPv4 resolver addresses per adapter alias."""
    script = (
        "Get-DnsClientServerAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue "
        "| Select-Object InterfaceAlias,ServerAddresses | ConvertTo-Json -Compress"
    )
    servers: dict[str, list[str]] = {}
    for record in netutil.ps_json(script, timeout=timeout):
        alias = str(record.get("InterfaceAlias", "")).strip()
        raw = record.get("ServerAddresses") or []
        if isinstance(raw, str):
            raw = [raw]
        addresses = []
        for value in raw:
            try:
                addresses.append(str(ipaddress.IPv4Address(str(value).strip())))
            except ValueError:
                continue
        if alias:
            servers[alias] = addresses
    return servers


def ipv6_global_addresses(*, timeout: float = 20.0) -> list[tuple[str, str]]:
    """(alias, address) for every routable IPv6 address (link-local excluded)."""
    script = (
        "Get-NetIPAddress -AddressFamily IPv6 -ErrorAction SilentlyContinue "
        "| Select-Object InterfaceAlias,IPAddress | ConvertTo-Json -Compress"
    )
    found: list[tuple[str, str]] = []
    for record in netutil.ps_json(script, timeout=timeout):
        alias = str(record.get("InterfaceAlias", "")).strip()
        text = str(record.get("IPAddress", "")).strip().split("%")[0]
        try:
            address = ipaddress.IPv6Address(text)
        except ValueError:
            continue
        if address.is_link_local or address.is_loopback or address.is_multicast:
            continue
        found.append((alias, str(address)))
    return found


def ipv6_egress(*, timeout: float = 4.0) -> tuple[str | None, str | None]:
    """Public IPv6 address, if IPv6 traffic can leave this machine at all."""
    return netutil.egress_ip(IPV6_EGRESS_URLS, timeout=timeout, family="ipv6")


# -- DNS client (RFC 1035, A records only) ---------------------------------


def _encode_name(name: str) -> bytes:
    out = b""
    for label in name.rstrip(".").split("."):
        data = label.encode("idna")
        if not data or len(data) > 63:
            raise LeakError(f"bad DNS label in {name!r}")
        out += bytes([len(data)]) + data
    return out + b"\x00"


def _skip_name(data: bytes, offset: int) -> int:
    while offset < len(data):
        length = data[offset]
        if length == 0:
            return offset + 1
        if length & 0xC0 == 0xC0:
            return offset + 2
        offset += 1 + length
    return offset


def parse_a_records(data: bytes) -> list[str]:
    """Every A record in a DNS response, with compression pointers handled."""
    if len(data) < 12:
        return []
    _ident, _flags, questions, answers, _ns, _ar = struct.unpack(">HHHHHH", data[:12])
    offset = 12
    for _ in range(questions):
        offset = _skip_name(data, offset) + 4
    ips: list[str] = []
    for _ in range(answers):
        offset = _skip_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, _rclass, _ttl, rdlen = struct.unpack(">HHIH", data[offset:offset + 10])
        offset += 10
        rdata = data[offset:offset + rdlen]
        offset += rdlen
        if rtype == 1 and rdlen == 4:
            ips.append(str(ipaddress.IPv4Address(rdata)))
    return ips


def dns_query(server: str, name: str = DNS_TEST_NAME, *, timeout: float = 2.5) -> DnsAnswer:
    """Ask one resolver directly over UDP; answering is measured, not inferred."""
    ident = random.randrange(0, 65536)
    packet = (
        struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0)
        + _encode_name(name)
        + struct.pack(">HH", 1, 1)
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    started = time.perf_counter()
    try:
        sock.sendto(packet, (server, 53))
        data, _peer = sock.recvfrom(2048)
    except OSError:
        return DnsAnswer(server=server)
    finally:
        sock.close()
    elapsed = (time.perf_counter() - started) * 1000.0
    return DnsAnswer(
        server=server,
        answered=True,
        ms=round(elapsed, 1),
        ips=parse_a_records(data),
    )


# -- the check -------------------------------------------------------------


def check(settings: config.Settings | None = None, *, log: Log | None = None) -> LeakReport:
    settings = settings or config.load()
    log = log or Log()
    nic = settings.nic_name

    adapter_ip = netutil.adapter_ipv4(nic)
    route = netutil.default_route_alias()
    dns = dns_by_adapter()
    vpn_dns: list[str] = []
    for alias, addresses in dns.items():
        if netutil.alias_matches(alias, nic):
            vpn_dns.extend(addresses)

    physical_dns: dict[str, list[str]] = {}
    online = netutil.connected_adapters()
    for alias, addresses in dns.items():
        if not addresses or netutil.alias_matches(alias, nic):
            continue
        if online and not any(netutil.alias_matches(alias, up) for up in online):
            continue
        physical_dns[alias] = list(addresses)

    answers: list[DnsAnswer] = []
    for alias, addresses in list(dns.items()):
        for address in addresses:
            answer = dns_query(address)
            answer.adapter = alias
            answers.append(answer)

    ipv6_addresses = ipv6_global_addresses()
    v6_egress, v6_url = ipv6_egress()

    report = LeakReport(
        connected=bool(adapter_ip),
        nic_name=nic,
        adapter_ip=adapter_ip,
        default_route=route,
        vpn_dns=vpn_dns,
        physical_dns=physical_dns,
        dns_answers=answers,
        ipv6_global=[
            (alias, address)
            for alias, address in ipv6_addresses
            if not netutil.alias_matches(alias, nic)
        ],
        ipv6_egress=v6_egress,
        ipv6_egress_url=v6_url,
    )
    log.info(
        "leak: "
        + ("connected" if report.connected else "not connected")
        + f", dns_leak={report.dns_leak}, ipv6_leak={report.ipv6_leak}, "
        + f"vpn_dns={report.vpn_dns or '-'}, ipv6_egress={v6_egress or '-'}"
    )
    return report


# -- opt-in mitigation -----------------------------------------------------


def _ps(script: str, *, timeout: float = 60.0) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


def set_ipv6_binding(alias: str, enabled: bool) -> tuple[bool, str]:
    """Enable/disable IPv6 on one adapter. Needs Administrator."""
    if not netutil.is_admin():
        raise LeakError(
            "changing an adapter binding needs an elevated shell "
            "(open PowerShell as Administrator, or pass the same command through `runas`)"
        )
    verb = "Enable" if enabled else "Disable"
    safe = alias.replace("'", "''")
    rc, output = _ps(
        f"{verb}-NetAdapterBinding -Name '{safe}' -ComponentID {IPV6_COMPONENT} -ErrorAction Stop"
    )
    return rc == 0, output.strip()[:300]


def block_ipv6(nic_name: str) -> list[str]:
    """Disable IPv6 on every physical adapter holding a global address."""
    targets: list[str] = []
    for alias, _address in ipv6_global_addresses():
        if netutil.alias_matches(alias, nic_name) or alias in targets:
            continue
        targets.append(alias)
    blocked: list[str] = []
    for alias in targets:
        ok, output = set_ipv6_binding(alias, False)
        if not ok:
            raise LeakError(f"could not disable IPv6 on '{alias}': {output or 'unknown error'}")
        blocked.append(alias)
    return blocked


def unblock_ipv6(aliases: list[str]) -> tuple[list[str], list[str]]:
    """Turn IPv6 back on. Returns (restored, errored) aliases."""
    restored: list[str] = []
    errors: list[str] = []
    for alias in aliases:
        try:
            ok, output = set_ipv6_binding(alias, True)
        except LeakError as exc:
            errors.append(f"{alias}: {exc}")
            continue
        if ok:
            restored.append(alias)
        else:
            errors.append(f"{alias}: {output or 'unknown error'}")
    return restored, errors
