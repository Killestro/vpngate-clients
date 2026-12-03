# Changelog

Notable changes to VPnGate. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html): a patch release fixes
behaviour without changing settings, files or the command line.

Each release also has a page under [docs/releases](docs/releases) with the full notes, and the tag
`vX.Y.Z` builds and publishes the binaries through GitHub Actions.

## [1.2.1] — 2026-12-03

Patch release for the Windows app. The Google TV app is unchanged and stays at 1.2.0.

### Fixed

- The window opened with every control dead to the mouse: the modal backdrop sets
  `display: flex`, which overrode the `hidden` attribute, so an invisible full-window
  overlay sat over the UI and swallowed every click. `hidden` now always wins, which
  also stops the country flag images rendering as empty boxes when they are meant to
  be hidden.
- Updating an installation failed with "the file is being accessed by another
  process". The updater asked a running VPnGate to quit and then copied immediately,
  while the exe and the WebView2 DLLs were still locked. It now waits for the process
  to actually exit, closes it by pid (including its children) if it does not, retries
  each locked file for a few seconds, and — if a file really cannot be replaced — names
  it and tells you to close VPnGate rather than failing half way through an update.

## [1.2.0] — 2026-12-03

The Google TV release. The desktop client is unchanged from 1.1.0; this release adds a second front
end for the same relay network, in `android/`.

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

## [1.1.0] — 2026-12-01

Feature release: country-pinned automatic connects with switch notifications, a sortable and
self-refreshing relay list, a close button that can quit cleanly, tray status colours, sensitive
details hidden by default, an About panel with an update check, and a redesigned window with flags,
a collapsible rail and selectable highlight colours.

### Added

- Country selection on Overview. Automatic connects and failover stay in the chosen country; when
  no relay there is usable, the fastest relay anywhere is used and a Windows notification explains
  the fallback.
- A Windows notification on every relay switch, naming the new country and whether the move stayed
  in the same country or changed it.
- Click-to-sort columns on the Relays page (Country, Endpoint, Ping, Speed, Sessions, Score), with a
  direction arrow and a second click to reverse.
- Automatic relay feed refresh (60 s by default), with an Auto switch in the toolbar and the interval
  in Settings.
- `close_action` setting: the X button either minimizes to the tray or warns, disconnects, restores
  the host and quits.
- Confirmation prompts before disconnecting or quitting; hiding to the tray stays silent.
- Tray icon in green when connected and red when not, polled every few seconds.
- About is now part of Settings: version, author, license, credits, and a GitHub release check with
  an optional startup check (`check_updates`).
- Connection details are masked by default; **Show details** reveals IPs, route and log path, and
  **Copy** is disabled while masked.
- **Refresh feed** shows a spinner while the feed is being fetched, the total relay count and the
  time of the last successful update. The window also keeps the count and time visible on Relays.
- Country flags on every relay row, beside the connected country on Overview and next to the window
  status pill. Flags are bundled locally (252 PNGs, no network request, no CSP change).
- A new **Uptime** column on Relays, plus tooltips for the operator, hostname, total users and exact
  uptime. The redundant two-letter country chip is gone; the flag carries it.
- **Refresh & connect fastest** on Overview: refreshes the feed, measures relays, and moves only when
  another relay is at least 15% faster. If the current relay is still the fastest, nothing is
  reconnected and no notification appears.
- Optional **Auto switch to fastest** on Overview and in Settings, with a configurable interval
  (`auto_switch_fastest`, `fastest_check_interval`). The watchdog performs the check while connected;
  a real switch raises the usual switched-relay notification.
- **Silent notifications** setting (`silent_notifications`) suppresses every Windows toast while
  keeping in-app messages.
- Collapsible left navigation: the rail folds to icons, remembers the choice, and keeps Settings at
  the bottom, visually separated from the three main sections.
- **Primary** and **secondary** highlight colours in Settings, with presets and a live preview
  (`primary_color`, `secondary_color`). The dark background stays fixed; the default is green
  highlights (`#42c983`) with blue secondary accents (`#4c9aff`).
- Page, card, relay-row, sort-arrow and modal animations, disabled under *Reduce motion*.

### Changed

- The tray's preferred-country submenu now edits `home_country`, the same setting as the Overview
  picker.
- Quit now disconnects gracefully instead of leaving the tunnel up; minimize-to-tray preserves the
  old behaviour.
- Settings moved to its own group at the bottom of the rail, and About moved inside it, so the main
  navigation is Overview, Relays and Diagnostics.
- Accent colours now come from CSS variables, so a theme change repaints the whole app without a
  restart.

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
