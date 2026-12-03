"""Settings: defaults plus an optional JSON overlay at .vpngate/config.json.

Stdlib only. Every knob the supervisor needs lives here so no module invents
its own constant.
"""

from __future__ import annotations

import json
import os
import re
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

    # Overview country picker: empty means "fastest anywhere". A code (JP, NL)
    # keeps automatic connects and failover inside that country; when no relay
    # there is usable the supervisor falls back to the fastest relay anywhere
    # and says so in a notification.
    home_country: str = ""

    # The window's X button: "tray" hides to the notification area, "quit"
    # asks, disconnects gracefully (route and IPv6 restored) and exits.
    close_action: str = "tray"

    # The Relays page fetches the feed again on its own; this is the interval
    # in seconds. The feed cache TTL still decides when vpngate.net is asked.
    auto_refresh_feed: bool = True
    auto_refresh_interval: int = 60

    # About page: check GitHub for a newer release on startup (and on demand).
    check_updates: bool = True

    # Appearance. The dark background is fixed; these two are the highlights.
    primary_color: str = "#42c983"
    secondary_color: str = "#4c9aff"

    # Suppress Windows toasts entirely (in-app messages still appear).
    silent_notifications: bool = False

    # Relay quality: check whether a faster relay has appeared and move to it.
    # The interval is in seconds; it only runs while connected and watching.
    auto_switch_fastest: bool = False
    fastest_check_interval: int = 300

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
        if (self.close_action or "").strip().lower() not in {"tray", "quit"}:
            self.close_action = "tray"
        self.home_country = (self.home_country or "").strip().upper()
        self.primary_color = normalise_colour(self.primary_color, "#42c983")
        self.secondary_color = normalise_colour(self.secondary_color, "#4c9aff")
        self.fastest_check_interval = max(60, int(self.fastest_check_interval or 300))

    @property
    def config_path(self) -> Path:
        return state_dir() / "config.json"

    def save(self) -> Path:
        path = self.config_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        return path


_COLOUR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalise_colour(value: object, fallback: str) -> str:
    text = str(value or "").strip()
    if not text.startswith("#"):
        text = "#" + text
    return text.lower() if _COLOUR_RE.match(text) else fallback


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
