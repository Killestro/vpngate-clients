"""Settings: defaults plus an optional JSON overlay at .vpngate/config.json.

Stdlib only. Every knob the supervisor needs lives here so no module invents
its own constant.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict, fields
from pathlib import Path


def project_root() -> Path:
    """Repository root: the folder that contains the vpngate package."""
    return Path(__file__).resolve().parent.parent


def state_dir() -> Path:
    """Where cache, blacklist and logs go. Override with VPNGATE_HOME."""
    override = os.environ.get("VPNGATE_HOME")
    return Path(override) if override else project_root() / ".vpngate"


@dataclass
class Settings:
    # Selection
    preferred_countries: list[str] = None  # type: ignore[assignment]
    exclude_countries: list[str] = None  # type: ignore[assignment]
    min_speed_mbps: float = 3.0
    max_sessions: int = 200

    # Probing
    probe_timeout: float = 1.5
    probe_attempts: int = 3
    probe_workers: int = 24

    # Feed
    feed_ttl: int = 600
    request_timeout: float = 20.0

    # Tunnel lifecycle
    connect_timeout: float = 45.0  # wait for the hub's DHCP lease
    verify_attempts: int = 3  # egress checks before calling it failed
    connect_attempts: int = 3  # nodes tried before giving up (auto-select)

    # Failover
    blacklist_ttl: int = 900
    watchdog_interval: int = 10
    watchdog_failures: int = 2
    refetch_rounds: int = 2  # full feed refetches after a candidate sweep runs dry

    # Desktop behaviour: keep watching after a connect (failover) instead of
    # connecting once. The tray "Stay connected" switch and the window's
    # checkbox both drive this one knob.
    stay_connected: bool = True

    # Full-tunnel containment (M6). On by default: SoftEther carries no IPv6,
    # so without this every browser bypasses the tunnel over IPv6. Implemented
    # as a reversible Windows Firewall rule (one UAC prompt per session) and
    # removed again by `disconnect`.
    block_ipv6: bool = True

    # Tunnel identity (VPNGate's documented public credentials)
    nic_name: str = "VPN"
    account_name: str = "autovpn"
    hub: str = "VPNGATE"
    username: str = "vpn"
    password: str = "vpn"
    vpncmd_path: str | None = None

    # Verification
    egress_urls: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.preferred_countries is None:
            self.preferred_countries = []
        if self.exclude_countries is None:
            self.exclude_countries = []
        if self.egress_urls is None:
            self.egress_urls = [
                "https://api.ipify.org",
                "https://ifconfig.me/ip",
            ]

    @property
    def config_path(self) -> Path:
        return state_dir() / "config.json"

    def save(self) -> Path:
        path = self.config_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        return path


def load(path: Path | None = None) -> Settings:
    """Defaults, then overlay values from the JSON file if it exists."""
    settings = Settings()
    path = path or settings.config_path
    if not path.exists():
        return settings
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    known = {f.name for f in fields(Settings)}
    for key, value in (raw or {}).items():
        if key in known:
            setattr(settings, key, value)
    return settings
