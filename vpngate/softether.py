"""SoftEther tunnel seam: `TunnelDriver`, its vpncmd implementation, preflight.

`TunnelDriver` is the single boundary between the brain (feed/select/probe) and
the tunnel. PC implements it with vpncmd; Android will implement it over AIDL.
Nothing else in the package spawns vpncmd or knows how the tunnel is built.

Two facts measured on this machine (M1) shape the whole file:

* VPNGate **does** push a full tunnel: the client NIC gets a 10.x DHCP lease,
  `0.0.0.0/0` via the adapter's gateway with metric 1, and DNS
  `10.234.254.254` + `8.8.8.8`. No route fixups are needed to connect.
* Egress IP is **not** the server IP: VPNGate exits through a shared pool
  (`public-nat-02.vpngate.v4.open.ad.jp`), so 219.100.37.31 exited as
  219.100.37.234. Verification therefore needs adapter + full-tunnel route +
  "egress changed from the ISP baseline", not "egress == server".
* `AccountDisconnect` can drop the physical adapter's IPv4 default gateway;
  `stop()` renews DHCP to put it back.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol

from . import config, netutil
from .feed import Server
from .state import Log
from .vpncmd import Vpncmd, VpncmdError, find_vpncmd


class TunnelDriver(Protocol):
    """The one seam. Implementations must be idempotent and language-proof."""

    def start(self, server: Server) -> None:  # connect to this server
        ...

    def stop(self) -> None:  # idempotent teardown
        ...

    def state(self) -> str:  # connecting | connected | failed | disconnected
        ...


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fatal: bool = True


def doctor(settings: config.Settings | None = None) -> list[Check]:
    """Preflight: service, vpncmd, NIC, admin, feed. Nothing is modified."""
    settings = settings or config.load()
    checks: list[Check] = []

    admin = netutil.is_admin()
    checks.append(
        Check(
            "administrator",
            admin,
            "elevated: NIC creation and route changes are possible"
            if admin
            else "not elevated: `NicCreate` and route/DNS changes will need UAC",
            fatal=False,
        )
    )

    status = netutil.service_status("sevpnclient")
    service_ok = status.lower() == "running"
    checks.append(
        Check(
            "sevpnclient service",
            service_ok,
            f"status: {status or 'not installed'}"
            + ("" if service_ok else " - run the M0 installer: reference/installers/vpngate-client/"),
        )
    )

    path = find_vpncmd(settings.vpncmd_path)
    if path is None:
        checks.append(
            Check(
                "vpncmd.exe",
                False,
                "not found in 'C:\\Program Files\\SoftEther VPN Client' (System32 stub does not count)",
            )
        )
    else:
        checks.append(Check("vpncmd.exe", True, str(path)))
        client = Vpncmd(path, timeout=25.0)

        nic_values: list[str] = []
        try:
            result = client.run("NicList")
        except VpncmdError as exc:
            checks.append(Check("vpncmd -> NicList", False, str(exc)))
        else:
            nic_values = _value_cells(result.stdout)
            checks.append(
                Check(
                    "vpncmd -> NicList",
                    result.ok,
                    f"{len(nic_values)} value(s) returned"
                    if result.ok
                    else result.output.strip()[:300],
                )
            )

        nic_ok = any(_same_nic(value, settings.nic_name) for value in nic_values)
        checks.append(
            Check(
                "virtual NIC",
                nic_ok,
                f"'{settings.nic_name}' present"
                if nic_ok
                else f"'{settings.nic_name}' missing: created once with NicCreate (needs elevation)"
                f" (vpncmd saw: {', '.join(nic_values) or 'nothing'})",
                fatal=False,
            )
        )

        try:
            result = client.run("AccountList")
        except VpncmdError as exc:
            checks.append(Check("vpncmd -> AccountList", False, str(exc)))
        else:
            checks.append(
                Check(
                    "vpncmd -> AccountList",
                    result.ok,
                    result.output.strip().splitlines()[-1][:200]
                    if result.output.strip()
                    else f"rc={result.rc}",
                )
            )

    try:
        from . import feed

        discovery = feed.discover(settings, force=True)
    except (RuntimeError, OSError) as exc:
        checks.append(Check("feed", False, f"unreachable: {exc}"))
    else:
        with_port = sum(1 for server in discovery.servers if server.port_known)
        checks.append(
            Check(
                "feed",
                True,
                f"{len(discovery.servers)} nodes, {len(discovery.countries())} countries, "
                f"{with_port} with a SoftEther port",
            )
        )

    ip, url = netutil.egress_ip(settings.egress_urls)
    checks.append(
        Check(
            "egress baseline",
            ip is not None,
            f"{ip} via {url}" if ip else "no public-IP endpoint answered",
        )
    )
    return checks


def _value_cells(output: str) -> list[str]:
    """Pull the value cells out of a SoftEther `label|value` table.

    SoftEther prints one `label|value` pair per line and the labels are
    localized, so labels are never matched. The names we look for (account,
    adapter) are values, which is language-proof.
    """
    values: list[str] = []
    for line in output.splitlines():
        if "|" not in line:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        candidate = cells[-1]
        if not candidate or set(candidate) <= {"-", "+", "="}:
            continue
        if candidate.lower() in {"value", "name"}:
            continue
        values.append(candidate)
    return values


def _same_nic(candidate: str, wanted: str) -> bool:
    """SoftEther remembers NICs as 'VPN' while Windows shows 'VPN - VPN Client'."""
    candidate = candidate.strip().lower()
    wanted = wanted.strip().lower()
    return candidate == wanted or candidate.startswith(wanted + " ") or wanted in candidate


class TunnelError(RuntimeError):
    """The tunnel could not be established or failed verification."""


@dataclass
class Verification:
    """Connection facts read from the OS, never parsed from vpncmd text."""

    nic_name: str
    server_ip: str = ""
    adapter_ip: str | None = None
    egress_ip: str | None = None
    egress_url: str | None = None
    baseline_ip: str | None = None
    default_route: str | None = None

    @property
    def adapter_up(self) -> bool:
        return bool(self.adapter_ip)

    @property
    def full_tunnel(self) -> bool:
        """The IPv4 default route runs through our adapter, not the ISP."""
        return bool(self.default_route) and _same_nic(self.default_route, self.nic_name)

    @property
    def egress_changed(self) -> bool:
        """Egress is a new IPv4 address (an unknown baseline cannot prove it)."""
        if not self.egress_ip:
            return False
        return self.baseline_ip is None or self.egress_ip != self.baseline_ip

    @property
    def egress_matches_server(self) -> bool:
        return bool(self.server_ip) and self.egress_ip == self.server_ip

    @property
    def ok(self) -> bool:
        return self.adapter_up and self.full_tunnel and self.egress_changed

    def summary(self) -> str:
        parts = []
        parts.append(f"adapter {self.adapter_ip}" if self.adapter_ip else "adapter down")
        if self.egress_ip:
            parts.append(f"egress {self.egress_ip}")
            if self.egress_matches_server:
                parts.append("matches server")
            elif self.adapter_up and self.server_ip:
                parts.append(f"not the server IP ({self.server_ip}): shared VPNGate NAT")
        else:
            parts.append("egress unknown")
        if self.baseline_ip:
            parts.append(f"baseline {self.baseline_ip}")
        parts.append(
            f"default route via '{self.default_route}'" if self.full_tunnel
            else f"default route via '{self.default_route}' (not the tunnel)"
        )
        return "  |  ".join(parts)


class SoftEtherDriver:
    """`TunnelDriver` over the SoftEther client service via vpncmd.

    One NIC (`VPN`) and one reusable account (`autovpn`) retargeted with
    `AccountSet`; no account churn, credentials survive. Connecting needs no
    elevation on this machine: the service owns the adapter and VPNGate pushes
    the routes.
    """

    def __init__(
        self,
        settings: config.Settings | None = None,
        *,
        client: Vpncmd | None = None,
        log: Log | None = None,
    ) -> None:
        self.settings = settings or config.load()
        self.log = log or Log()
        self.client = client or Vpncmd(self.settings.vpncmd_path, timeout=60.0)

    # -- inventory -------------------------------------------------------
    def _nic_names(self) -> list[str]:
        result = self.client.run("NicList")
        if not result.ok:
            raise VpncmdError(f"NicList failed (rc={result.rc}): {result.output.strip()[:300]}")
        return _value_cells(result.stdout)

    def _account_names(self) -> list[str]:
        result = self.client.run("AccountList")
        if not result.ok:
            raise VpncmdError(f"AccountList failed (rc={result.rc}): {result.output.strip()[:300]}")
        return _value_cells(result.stdout)

    def ensure_nic(self) -> bool:
        """True when the NIC had to be created. Idempotent."""
        name = self.settings.nic_name
        if any(_same_nic(value, name) for value in self._nic_names()):
            return False
        self.client.run_ok("NicCreate", name)
        self.log.info(f"tunnel: created virtual NIC '{name}'")
        return True

    def ensure_account(self, server: Server) -> bool:
        """True when the account had to be created. Idempotent."""
        settings = self.settings
        name = settings.account_name
        existing = {value.strip().lower() for value in self._account_names()}
        created = False
        if name.lower() not in existing:
            self.client.run_ok(
                "AccountCreate",
                name,
                f"/SERVER:{server.ip}:{server.se_port}",
                f"/HUB:{settings.hub}",
                f"/USERNAME:{settings.username}",
                f"/NICNAME:{settings.nic_name}",
            )
            self.client.run_ok(
                "AccountPasswordSet", name, f"/PASSWORD:{settings.password}", "/TYPE:standard"
            )
            created = True
            self.log.info(f"tunnel: created account '{name}'")
        # Let the service heal transient drops; hide the GUI status window.
        self.client.run_ok("AccountRetrySet", name, "/NUM:0", "/INTERVAL:5")
        self.client.run_ok("AccountStatusHide", name)
        return created

    # -- lifecycle -------------------------------------------------------
    def start(self, server: Server, baseline: str | None = None) -> Verification:
        """Retarget the reusable account, connect, and verify from the OS.

        `baseline` is the egress the host had *before any tunnel*: a caller that
        already holds a session passes the recorded one, so connecting again
        while a tunnel is up does not mistake the tunnel's own exit for the ISP.
        """
        settings = self.settings
        if not server.se_port:
            raise TunnelError(f"{server.ip} has no SoftEther port in today's feed")

        if netutil.adapter_ipv4(settings.nic_name):
            self.log.info("tunnel: adapter already up; tearing the live session down first")
            self.stop()

        if baseline is None:
            baseline, _url = netutil.egress_ip(settings.egress_urls)
        self.log.info(f"tunnel: baseline egress {baseline or 'unknown'}")

        self.ensure_nic()
        self.ensure_account(server)
        self.client.run_ok(
            "AccountSet",
            settings.account_name,
            f"/SERVER:{server.ip}:{server.se_port}",
            f"/HUB:{settings.hub}",
        )
        self.client.run_ok("AccountConnect", settings.account_name)
        self.log.info(f"tunnel: AccountConnect {server.ip}:{server.se_port}")

        verification = self.wait_until_up(server, baseline)
        if not verification.ok:
            self.log.error(f"tunnel: verification failed: {verification.summary()}")
            self.stop()
            raise TunnelError(f"connected but not verified: {verification.summary()}")
        self.log.info(f"tunnel: verified: {verification.summary()}")
        return verification

    def wait_until_up(self, server: Server, baseline: str | None = None) -> Verification:
        """Wait for the hub's DHCP lease, then check egress a few times."""
        deadline = time.time() + self.settings.connect_timeout
        while time.time() < deadline:
            if netutil.adapter_ipv4(self.settings.nic_name):
                break
            time.sleep(1.5)
        verification = self.inspect(server, baseline)
        for attempt in range(1, max(1, self.settings.verify_attempts)):
            if verification.ok:
                return verification
            time.sleep(2.0)
            verification = self.inspect(server, baseline)
        return verification

    def inspect(self, server: Server | None = None, baseline: str | None = None) -> Verification:
        """Snapshot the facts that decide "connected" - cheap and read-only."""
        egress, url = netutil.egress_ip(self.settings.egress_urls)
        return Verification(
            nic_name=self.settings.nic_name,
            server_ip=server.ip if server else "",
            adapter_ip=netutil.adapter_ipv4(self.settings.nic_name),
            egress_ip=egress,
            egress_url=url,
            baseline_ip=baseline,
            default_route=netutil.default_route_alias(),
        )

    def stop(self) -> str:
        """Idempotent teardown, then put the host's IPv4 default route back."""
        settings = self.settings
        result = self.client.run("AccountDisconnect", settings.account_name, timeout=60)
        if not result.ok:
            # Already down is a success for an idempotent stop.
            self.log.info(f"tunnel: AccountDisconnect rc={result.rc} (treating as already down)")

        deadline = time.time() + 20.0
        while time.time() < deadline:
            if not netutil.adapter_ipv4(settings.nic_name):
                break
            time.sleep(1.0)

        report = netutil.ensure_default_route(settings.nic_name)
        if report:
            self.log.warn(f"tunnel: {report}")
        self.log.info("tunnel: disconnected")
        return report

    def state(self) -> str:
        """connecting | connected | disconnected - from the adapter, not text."""
        if netutil.adapter_ipv4(self.settings.nic_name):
            return "connected"
        return "disconnected"
