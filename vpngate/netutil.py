"""Windows/network helpers: admin check, self-elevation, egress and adapter IPs.

Nothing here parses localized console text for tunnel state. Adapter addresses
come from PowerShell's structured output, and "are we connected" is answered by
comparing the egress IP with the server IP.
"""

from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import subprocess
import sys
import urllib.request

from .feed import USER_AGENT

CREATE_NO_WINDOW = 0x08000000


def is_admin() -> bool:
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


def self_elevate(extra_args: list[str] | None = None) -> bool:
    """Relaunch this process elevated. True if the UAC prompt was accepted.

    The caller must exit the unprivileged process afterwards; there is exactly
    one place that decides to elevate.
    """
    if os.name != "nt":
        return False
    args = list(extra_args if extra_args is not None else sys.argv[1:])
    # Quote every argument so paths with spaces survive ShellExecuteW.
    quoted = " ".join(f'"{arg}"' if " " in arg else arg for arg in args)
    params = f'"{sys.executable}" -m vpngate {quoted}'
    try:
        result = ctypes.windll.shell32.ShellExecuteW(  # type: ignore[attr-defined]
            None, "runas", sys.executable, params, None, 1
        )
    except (AttributeError, OSError):
        return False
    return int(result) > 32


def ps_json(script: str, *, timeout: float = 20.0) -> list[dict]:
    """Run a PowerShell snippet whose output is JSON and return its objects."""
    output = _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    ).strip()
    if not output:
        return []
    try:
        records = json.loads(output)
    except ValueError:
        return []
    if isinstance(records, dict):
        records = [records]
    return [record for record in records if isinstance(record, dict)]


def _run(cmd: list[str], timeout: float = 15.0) -> str:
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return completed.stdout or ""


def egress_ip(
    urls: list[str],
    *,
    timeout: float = 3.0,
    family: str = "ipv4",
) -> tuple[str | None, str | None]:
    """(ip, url) from the first public-IP endpoint that answers with an IP.

    `family="ipv6"` is the leak probe: an IPv6 answer means traffic left the
    machine without crossing the IPv4 tunnel.
    """
    for url in urls:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                text = response.read(256).decode("utf-8", errors="replace").strip()
        except (OSError, ValueError):
            continue
        try:
            address = ipaddress.ip_address(text.split()[0])
        except (ValueError, IndexError):
            continue
        # IPv4 by default: an IPv6 answer cannot be compared with a server's
        # IPv4 and is what a broken IPv4 stack falls back to (fake success).
        wanted = ipaddress.IPv6Address if family == "ipv6" else ipaddress.IPv4Address
        if not isinstance(address, wanted):
            continue
        return str(address), url
    return None, None


def _ip_records(*, timeout: float = 15.0) -> list[dict]:
    script = (
        "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue "
        "| Select-Object InterfaceAlias,IPAddress | ConvertTo-Json -Compress"
    )
    output = _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    ).strip()
    if not output:
        return []
    try:
        records = json.loads(output)
    except ValueError:
        return []
    if isinstance(records, dict):
        records = [records]
    return [record for record in records if isinstance(record, dict)]


def alias_matches(candidate: str, wanted: str) -> bool:
    """SoftEther calls the NIC 'VPN'; Windows calls it 'VPN - VPN Client'."""
    candidate = (candidate or "").strip().lower()
    wanted = (wanted or "").strip().lower()
    if not candidate or not wanted:
        return False
    # 169.254 link-local addresses mean "no address yet", but the alias is real.
    return candidate == wanted or wanted in candidate or candidate in wanted


# Internal alias kept so the existing call sites stay unchanged.
_alias_matches = alias_matches


def adapter_ipv4s(alias: str, *, timeout: float = 15.0) -> list[str]:
    """Usable IPv4 addresses on the named adapter, routable ones first.

    The SoftEther NIC keeps a 169.254 link-local address while it waits for the
    hub's DHCP lease, so link-local and loopback are never reported as "up".
    """
    if os.name != "nt":
        return []
    addresses: list[str] = []
    for record in _ip_records(timeout=timeout):
        # PowerShell uses "VPN - VPN Client" as the alias of the client's NIC.
        if not _alias_matches(str(record.get("InterfaceAlias", "")), alias):
            continue
        text = str(record.get("IPAddress", "")).strip()
        try:
            address = ipaddress.IPv4Address(text)
        except ValueError:
            continue
        if address.is_link_local or address.is_loopback:
            continue
        addresses.append(str(address))
    # Prefer a private tunnel address over anything else the adapter holds.
    addresses.sort(key=lambda value: not ipaddress.IPv4Address(value).is_private)
    return addresses


def adapter_ipv4(alias: str, *, timeout: float = 15.0) -> str | None:
    """First usable IPv4 address of the named network adapter, or None.

    Uses Get-NetIPAddress JSON: structured, so no localized console parsing and
    no dependence on the column order of `ipconfig`.
    """
    addresses = adapter_ipv4s(alias, timeout=timeout)
    return addresses[0] if addresses else None


def default_routes(*, timeout: float = 20.0) -> list[tuple[str, str, int]]:
    """IPv4 default routes as (interface alias, next hop, metric)."""
    if os.name != "nt":
        return []
    script = (
        "Get-NetRoute -AddressFamily IPv4 -ErrorAction SilentlyContinue "
        "| Where-Object { $_.DestinationPrefix -eq '0.0.0.0/0' } "
        "| Select-Object InterfaceAlias,NextHop,RouteMetric | ConvertTo-Json -Compress"
    )
    output = _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    ).strip()
    if not output:
        return []
    try:
        records = json.loads(output)
    except ValueError:
        return []
    if isinstance(records, dict):
        records = [records]
    routes: list[tuple[str, str, int]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        try:
            metric = int(record.get("RouteMetric") or 0)
        except (TypeError, ValueError):
            metric = 0
        routes.append((
            str(record.get("InterfaceAlias", "")).strip(),
            str(record.get("NextHop", "")).strip(),
            metric,
        ))
    return routes


def default_route_alias(*, timeout: float = 20.0) -> str | None:
    """Alias of the lowest-metric IPv4 default route."""
    routes = default_routes(timeout=timeout)
    if not routes:
        return None
    return min(routes, key=lambda route: route[2])[0]


def connected_adapters(*, timeout: float = 20.0) -> list[str]:
    """Aliases of adapters whose link is up."""
    if os.name != "nt":
        return []
    script = (
        "Get-NetAdapter -ErrorAction SilentlyContinue "
        "| Where-Object { $_.Status -eq 'Up' } "
        "| Select-Object InterfaceAlias | ConvertTo-Json -Compress"
    )
    output = _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    ).strip()
    if not output:
        return []
    try:
        records = json.loads(output)
    except ValueError:
        return []
    if isinstance(records, dict):
        records = [records]
    return [
        str(record.get("InterfaceAlias", "")).strip()
        for record in records
        if isinstance(record, dict) and str(record.get("InterfaceAlias", "")).strip()
    ]


def renew_dhcp(alias: str, *, timeout: float = 90.0) -> bool:
    """Renew one adapter's IPv4 lease (no elevation needed for a DHCP renew)."""
    if os.name != "nt":
        return False
    try:
        completed = subprocess.run(
            ["ipconfig", "/renew", alias],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def ensure_default_route(nic_name: str, *, timeout: float = 90.0) -> str:
    """Make sure a physical adapter still carries an IPv4 default route.

    Measured on this machine (M1): `AccountDisconnect` can take the physical
    adapter's IPv4 default gateway with it, leaving only IPv6 working. A DHCP
    renew on the connected non-VPN adapter restores it without elevation.
    Returns a one-line report; an empty string means nothing had to be done.
    """
    routes = default_routes()
    if any(not _alias_matches(alias, nic_name) for alias, _hop, _metric in routes):
        return ""
    for alias in connected_adapters():
        if _alias_matches(alias, nic_name):
            continue
        if not renew_dhcp(alias, timeout=timeout):
            continue
        if any(
            _alias_matches(route_alias, alias)
            for route_alias, _hop, _metric in default_routes()
        ):
            return f"restored the IPv4 default route on '{alias}' (dhcp renew)"
    return "no IPv4 default route on a physical adapter: reconnect the network"


def service_status(name: str = "sevpnclient") -> str:
    """'Running' / 'Stopped' / '' when the service is not installed."""
    if os.name != "nt":
        return ""
    script = (
        f"(Get-Service -Name '{name}' -ErrorAction SilentlyContinue).Status"
    )
    return _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=15.0,
    ).strip()
