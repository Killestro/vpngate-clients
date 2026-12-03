# Changelog

Notable changes to VPnGate. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html): a patch release fixes
behaviour without changing settings, files or the command line.

Each release also has a page under [docs/releases](docs/releases) with the full notes, and the tag
`vX.Y.Z` builds and publishes the binaries through GitHub Actions.

## [Unreleased]

First Android build, for Google TV. It is in `android/` and builds its own APK; the desktop
client is unchanged.

### Added

- Google TV app (`net.vpngate.tv`) with Overview, Relays, Settings and Diagnostics, reached with
  the D-pad from a left rail, with no touch input and no text entry.
- The desktop engine ported to pure Kotlin: feed CSV and host-table parsing joined on IP, country
  and quality filters, TCP latency probing, ranking, TTL blacklist, `.ovpn` profile rewrite.
- Tunnel through OpenVPN for Android's external API (`startVPN` with an inline profile,
  `disconnect`), behind the same backend seam the desktop client uses for SoftEther.
- Verification from Android itself: `TRANSPORT_VPN` network, public IP read through that network,
  compared with the pre-connect baseline, plus DNS and an IPv6 leak warning.
- Watchdog with failover, an ongoing notification with a Disconnect action, connect on launch and
  start on boot; the feed and port table are cached so profiles survive a cold start.
- 24 JVM unit tests for the engine and the supervisor.

### Not yet verified

- Nothing has run on a television or emulator: the AIDL binding, remote focus order and real
  failover timing are untested.

## [1.0.1] — 2026-12-01

Bug fix for 1.0.0: the window would not scroll, so the bottom of every page was unreachable without
resizing the window.

### Fixed

- The content area now scrolls inside the 100vh shell instead of growing past it and being clipped
  by `body { overflow: hidden }`. Overview, Relays, Settings and Diagnostics all reach their last row.
- The sidebar scrolls on a short window, so the navigation and version chip stay reachable.
- The content area reserves the scrollbar gutter, so a page swap no longer shifts the layout.

## [1.0.0] — 2026-11-30

First public release: a Windows desktop client for VPNGate.

### Added

- Desktop window (WebView2) with Overview, Relays, Settings and Diagnostics, live traffic graphs and
  measured ping per relay.
- Automatic relay selection: country filter, TCP latency probing, ranking, connection.
- Tunnel verification from Windows networking state, not from `vpncmd` status text.
- Watchdog with failover and a blacklist of dead relays.
- Tray icon with quick settings, current IP in the tooltip, and Windows toasts.
- Leak check (per-adapter DNS resolvers plus IPv6 egress) and optional IPv6 containment.
- Setup exe that detects fresh install, repair, update and uninstall, and ships a real uninstaller.
- The same engine on the command line: `doctor`, `servers`, `list`, `test`, `connect`, `status`,
  `leak`, `disconnect`, with `--json` throughout.
