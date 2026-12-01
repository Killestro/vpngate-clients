# Changelog

Notable changes to VPnGate. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html): a patch release fixes
behaviour without changing settings, files or the command line.

Each release also has a page under [docs/releases](docs/releases) with the full notes, and the tag
`vX.Y.Z` builds and publishes the binaries through GitHub Actions.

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
