# VPnGate

**A VPN client for VPNGate, on Windows and Google TV.** It finds a working free relay, connects to it, verifies the tunnel from the operating system rather than from the VPN tool's own status text, and switches relays automatically when the one it is on dies. Two front ends share one engine: a Windows desktop client with a tray icon, and a Google TV app driven entirely by the remote.

![License: MIT](https://img.shields.io/badge/license-MIT-blue)
![Platform: Windows 10 / 11 x64](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-0078D4)
![Platform: Android TV](https://img.shields.io/badge/platform-Android%20TV-3DDC84)
![Version: 1.2.1](https://img.shields.io/badge/version-1.2.1-green)

> **VPNGate relays are run by volunteers, and their traffic is visible to whoever operates the node.** Use this for geo-restricted browsing and for unblocking sites — not for banking, logins, or anything you would not route through a stranger's server.

---

## Two apps, one engine

|  | **Windows desktop** | **Google TV** |
|---|---|---|
| Source | `vpngate/` — Python, standard library only | `android/` — Kotlin, engine unit-tested on the JVM |
| Tunnel | SoftEther VPN Client, driven through `vpncmd.exe` | OpenVPN for Android, driven through its external API |
| Download | `VPnGate-Setup-1.2.1.exe`, `VPnGate-1.2.1-portable.zip` | `VPnGate-TV-1.2.0.apk` |
| Input | mouse and keyboard, tray icon, Windows toasts | D-pad remote, no touch UI, no text entry |
| Connected means | adapter IPv4, lowest-metric default route, changed egress IP | `TRANSPORT_VPN` network, public IP read through it, changed egress IP |
| IPv6 | optional leak **blocking** (needs Administrator) | leak **warning** — the tunnel belongs to another app |
| In depth | [below](#what-the-windows-app-does) | [docs/android-tv.md](docs/android-tv.md) |

Both run the same relay pipeline — filter the VPNGate feed, probe real TCP handshakes, rank,
connect, verify from the OS, watch, blacklist and fail over — so a relay that behaves well on the PC
behaves the same way on the TV.

---

## What the Windows app does

- **Finds a relay for you.** Pick a country — or leave *Fastest (any country)* — probe the best candidates by real TCP latency, rank them, connect.
- **Stays in your country.** The Overview country picker keeps automatic connects and failover inside that country. If no relay there is usable it falls back to the fastest relay anywhere and tells you so.
- **Proves it worked.** Connected means three facts read from Windows: the virtual adapter has an IPv4 address, the lowest-metric default route is on that adapter, and the egress IP differs from the pre-connect baseline.
- **Stays connected.** A watchdog re-checks the tunnel, blacklists dead relays, and fails over to the next best one without you touching anything. Every switch raises a Windows notification naming the new country and whether it stayed in the same one or moved.
- **Sorts and refreshes itself.** Click any heading on the Relays page to sort, click again to reverse. A spinner and the last-updated time show every feed refresh, the toolbar counts all relays and the matches, and every row carries its country flag and uptime. The list reloads on its own every minute; **Auto** in the toolbar turns that off.
- **Moves to a faster relay when one appears.** **Refresh & connect fastest** refreshes the feed and measures relays, then switches only when another relay is at least 15% faster; if the current relay is still the best, nothing reconnects and no notification appears. **Auto switch to fastest** does the same check periodically while connected (off by default).
- **Fits the way you work.** The navigation rail collapses to icons and remembers it, Settings sits apart at the bottom with About inside it, and the primary and secondary highlight colours are yours to choose. The default is a dark window with green highlights; notifications can be silenced without hiding in-app messages.
- **Lives in the notification area.** The tray icon is green while connected and red while not. Closing the window hides it silently; the tray has quick settings, the current IP, and Windows toasts on connect, switch, disconnect and error.
- **Checks for updates.** The About panel in Settings reports the running version and asks GitHub for the latest release, on startup if you leave the setting on.
- **Keeps secrets out of sight.** Connection details mask the server, IPs, route and log path until you press **Show details**.
- **Checks for leaks.** Reports the resolvers each adapter uses (with a real DNS query) and measures IPv6 egress — the common hole in a SoftEther tunnel.
- **Installs like a normal Windows app.** A single setup exe, Start menu and desktop shortcuts, an entry in Apps & features, and a real uninstaller.

The tunnel itself is the **SoftEther VPN Client**, driven through its own `vpncmd.exe`. The app around it is **Python, standard library only** — no pip at runtime, no venv, no dependency rot. The TV app does the same work on Android, where there is no system OpenVPN: it drives **OpenVPN for Android** instead, with the same engine ported to Kotlin.

---

## Download and install

Grab the latest from the [**Releases page**](../../releases).

### Windows desktop

| Asset | What it is |
|---|---|
| `VPnGate-Setup-1.2.1.exe` | The installer (~37 MB). Recommended |
| `VPnGate-1.2.1-portable.zip` | The same app as a folder, for running without installing |
| `VPnGate-TV-1.2.0.apk` | The Google TV app, for sideloading — see [Google TV app](#google-tv-app) |
| `SHA256SUMS.txt` | Checksums for all three |

#### Before you install (Windows)

1. **Windows 10 or 11, x64.**
2. **SoftEther VPN Client 4.44 build 9807** — the tunnel driver. Download the VPNGate-packaged client from [vpngate.net](https://www.vpngate.net/en/download.aspx) and install it first. VPnGate drives it; it does not ship it.
3. **WebView2 runtime** — included with Windows 11 and current Windows 10. If it is missing, the app says so and can fall back to your browser.

#### Install (Windows)

1. Run `VPnGate-Setup-1.2.1.exe`.
2. Choose **All users** (`C:\Program Files\VPnGate`, asks for Administrator once) or **Just me** (`%LOCALAPPDATA%\Programs\VPnGate`, no prompt).
3. Pick shortcuts and whether to start with Windows, then **Install**.

The setup exe knows what is already on the PC. On a second run it shows the installed version and how many of its files are still intact, and offers **Repair** (restore missing or damaged files), **Update** (when the setup is newer) or **Uninstall** — instead of blindly reinstalling.

> **SmartScreen:** the build is not code-signed, so Windows may show "Windows protected your PC". Click **More info → Run anyway**, or check the SHA-256 against `SHA256SUMS.txt` first.

#### Uninstall (Windows)

Use **Settings → Apps → Installed apps → VPnGate → Uninstall**, or run `Uninstall VPnGate.exe` in the install folder. Both remove the files, shortcuts, registry entry and any IPv6 firewall rule the app added. Your settings and logs in `%LOCALAPPDATA%\VPnGate` are kept unless you ask for a full removal.

### Google TV

| Asset | What it is |
|---|---|
| `VPnGate-TV-1.2.0.apk` | The TV app (~4 MB), for sideloading. Android 5.0+ with the leanback launcher |

1. Install **OpenVPN for Android** (`de.blinkt.openvpn`) on the TV — that is the tunnel engine. VPnGate TV drives it and ships none of it.
2. Turn on **Settings → System → Developer options → Network debugging** (and USB debugging, if the set offers it).
3. From a PC on the same network:

```
adb connect 192.168.1.50:5555        # the TV's address
adb install -r VPnGate-TV-1.2.0.apk
```

4. Open VPnGate TV, press **Connect** on Overview, and grant access from **Diagnostics** if it asks. The APK is signed with the debug key, so it installs by sideload rather than from a store.

No TV handy? An Android TV emulator runs the same APK on a PC — the commands are in
[docs/android-tv.md](docs/android-tv.md).

---

## Using the Windows app

The main window has four pages:

| Page | What is there |
|---|---|
| **Overview** | Connection state with the country flag, current relay, a country picker, adapter and egress IP, uptime, connect/disconnect, **Refresh & connect fastest**, auto-switch and stay-connected switches, live download and upload graphs, and connection details that stay masked until **Show details** |
| **Relays** | Country flags, the feed table with a country filter, click-to-sort columns including uptime, measured ping for every node, all-relay and matching counts, last-updated time, automatic refresh, and connect to any row |
| **Settings** | Appearance (primary and secondary colours), connection, relay selection and auto switching, feed, close button, notifications, update checks, and the About panel with version, credits and **Check for updates** |
| **Diagnostics** | Preflight checks, the DNS/IPv6 leak report, and IPv6 blocking |

The tray icon (right-click) gives you the things you actually change:

```
VPnGate | Connected - Japan 219.100.37.6:443
IP 10.236.11.42
Disconnect                        <- default item (asks first)
Reconnect on a new relay
Quick settings >  Start with Windows             [x]
                  Stay connected (auto-failover) [x]
                  Block IPv6 leaks               [x]
                  Preferred country > Japan [JP] (42)
Check for leaks
Open log folder
Open VPnGate
Quit                              <- asks, disconnects, restores, exits
```

The rail collapses to icons with the arrow at its top; the choice is remembered. Settings is the last item, separated from Overview, Relays and Diagnostics.

By default closing the window hides it to the tray, silently, as every VPN client does. Set **Settings → Close button** to *Quit and disconnect* if you would rather have the X end the session: it warns first, stops the watchdog, disconnects SoftEther, restores the IPv4 default route and reverses any IPv6 change before exiting. The tray **Quit** does the same, and both warn first. The tray dot is green while the tunnel is up and red while it is not.

---

## Command line

The same engine is available as a CLI. From the repository root, with Python 3.10 or newer:

```
py -3 -m vpngate ui                        # the app: window + tray icon
py -3 -m vpngate connect --country JP      # connect to Japan, leave the tunnel up
py -3 -m vpngate connect --fastest --watch # keep the best relay up, fail over as needed
py -3 -m vpngate status                    # what is connected, and is it verified
py -3 -m vpngate leak                      # DNS and IPv6 leak check
py -3 -m vpngate disconnect                # tear down and restore the host
```

| Command | Purpose |
|---|---|
| `doctor` | Read-only preflight: Administrator, the `sevpnclient` service, the real `vpncmd.exe`, the virtual NIC, accounts, the live feed, the egress baseline |
| `servers` | Feed health: source, cache age, node count, how many publish a SoftEther port, per-country counts |
| `list` | Candidate table straight from the feed, no probing (`--country`, `--limit`, `--sort`) |
| `test` | Probed latency table: the minimum of N TCP handshakes to each node's SoftEther port |
| `connect` | Manual (`--server N|IP[:PORT]`), by country, `--fastest`, `--interactive`, and `--watch` for the watchdog with failover |
| `status` | Current state as a panel, a live panel (`--watch`) or JSON |
| `leak` | Per-adapter resolvers with real DNS answers, IPv6 egress, `--block-ipv6` / `--unblock-ipv6` |
| `disconnect` | Idempotent teardown; restores the IPv4 default route and any IPv6 binding it changed |
| `ui` | The desktop app (`--classic` for the original Tkinter window, `--minimized` to start in the tray) |

Every reporting command has `--json`, and `-h` on any command lists its flags in full.

**Exit codes:** `0` success, `1` failed (no reachable node, verification failed, a leak was found, a fatal `doctor` check), `3` unavailable (for example `leak` while disconnected), `130` interrupted.

---

## How a server is chosen

1. **Filter** — SoftEther port known, country match, not excluded, fast enough, not crowded, not blacklisted.
2. **Shortlist** — the best `--top` nodes by VPNGate's own score.
3. **Probe** — concurrent TCP connects to the SoftEther port; the fastest handshake wins.
4. **Rank** — measured latency, then a preference for port 443, then fewer sessions, then score.
5. **Connect** — one reusable SoftEther account retargeted per node, with the service's own retry enabled.
6. **Verify** — from the OS: adapter IPv4, lowest-metric default route on the adapter, egress IP changed from the baseline.
7. **Fail over** — a failed connect or a failed watchdog check blacklists that relay and moves to the next candidate.

`vpncmd` status text is **never parsed** — it is localized and unreliable. Two measured properties of VPNGate shape the design: it pushes a full tunnel itself (no route or DNS fixups), and its relays exit through a shared NAT pool, so the egress IP usually differs from the server IP. That is reported, never required.

### DNS and IPv6

Measured on a verified session: **DNS is clean** — the hub pushes its own resolvers, which become the lowest-metric ones. **IPv6 leaks** — SoftEther 4.44 pushes no IPv6, so IPv6 traffic leaves outside the tunnel. Use `--block-ipv6` on the CLI, or **Block IPv6 leaks** in the app, to disable IPv6 on physical adapters that hold a global address; `disconnect` puts it back. It needs Administrator and is never switched on implicitly.

---

## Configuration

Defaults live in `vpngate/config.py`. Override any key in `config.json`:

- installed app: `%LOCALAPPDATA%\VPnGate\config.json`
- from source: `.vpngate/config.json`

| Key | Default | Effect |
|---|---|---|
| `preferred_countries` | `[]` | used when no country is given; empty means any |
| `exclude_countries` | `[]` | never select these |
| `min_speed_mbps` | `3.0` | drop slower nodes |
| `max_sessions` | `200` | drop crowded nodes |
| `probe_timeout` / `probe_attempts` | `1.5` / `3` | seconds per TCP probe, and probes per node |
| `feed_ttl` | `600` | seconds a cached feed stays fresh |
| `connect_timeout` / `verify_attempts` | `45.0` / `3` | wait for a lease, then checks before giving up |
| `blacklist_ttl` | `900` | seconds a failed relay is skipped |
| `watchdog_interval` / `watchdog_failures` | `10` / `2` | how often to check, and how many bad checks trigger failover |
| `stay_connected` | `true` | keep watching and failing over after a connect |
| `home_country` | `""` | country for automatic connects and failover; empty means fastest anywhere |
| `close_action` | `"tray"` | X button: `"tray"` hides, `"quit"` warns, disconnects and restores the host |
| `auto_refresh_feed` / `auto_refresh_interval` | `true` / `60` | refresh the Relays page automatically, and how often in seconds |
| `check_updates` | `true` | ask GitHub for a newer release once on startup |
| `primary_color` / `secondary_color` | `"#42c983"` / `"#4c9aff"` | highlight colours (`#rrggbb`); the dark background is fixed |
| `silent_notifications` | `false` | suppress every Windows toast; in-app messages still appear |
| `auto_switch_fastest` / `fastest_check_interval` | `false` / `300` | periodically check whether a faster relay exists, and how often in seconds (minimum 60) |
| `block_ipv6` | `false` | make IPv6 blocking the default |
| `nic_name` / `account_name` / `hub` | `"VPN"` / `"autovpn"` / `"VPNGATE"` | the SoftEther objects VPnGate uses |
| `vpncmd_path` | `null` | explicit `vpncmd.exe` or its folder |

State, cache and logs go to `%LOCALAPPDATA%\VPnGate` (installed) or `.vpngate/` (source): `feed-cache.json`, `blacklist.json`, `session.json`, `lock.json`, and `logs/vpngate.log`.

Environment variables: `VPNGATE_HOME` moves the state folder, `VPNGATE_VPNCMD` points at `vpncmd.exe` when auto-detection fails.

---

## Google TV app

An Android build for Google TV lives in [`android/`](android/) — same engine, same
verification rule, same failover, on a remote control instead of a mouse.

Android has no system OpenVPN, so the tunnel is delegated to **OpenVPN for Android**
(`de.blinkt.openvpn`), which the app drives through its documented external API. The
relay list is still selected, probed and ranked here, and "connected" still means
the OS reports a VPN transport, a public IP is readable through it, and that IP is
not the pre-connect one.

| Page | What it does |
|---|---|
| Overview | State, the big Connect/Disconnect button, relay, egress, latency, uptime, IPv6 warning, log tail |
| Relays | The feed as a focusable list; measure ping on the best 60; centre a row to connect to it |
| Settings | Country, minimum speed, max sessions, watchdog interval and failures, background/boot/auto-connect, IPv6 warning |
| Diagnostics | OS network facts, IPv6 leak check, whether the OpenVPN client is installed and authorised, disconnect, log |

It is installed from the APK in [Download and install → Google TV](#google-tv): OpenVPN for Android
first, then the APK over `adb`, then **Connect** on Overview. The app is leanback-only, has no touch
UI and requires no text entry. The full feature list, the architecture, the build commands and an
honest account of what has actually been run on a device are in
[docs/android-tv.md](docs/android-tv.md).

---

## Build from source

Running from source needs only Python 3.10+ — no packages:

```
py -3 -m vpngate doctor
py -3 -m vpngate ui
```

Building the Windows app and installer needs PyInstaller, pywebview and pythonnet as *build tooling*:

```
py -3 -m venv .vpngate/build-venv
.vpngate/build-venv/Scripts/python.exe -m pip install pyinstaller pywebview pythonnet
.vpngate/build-venv/Scripts/python.exe packaging/build_exe.py
```

Outputs, all in `dist/` (gitignored):

| File | What |
|---|---|
| `dist/VPnGate/VPnGate.exe` | the app, one folder — a tray app that unpacks itself on every start would be slower and more fragile |
| `dist/VPnGate/Uninstall VPnGate.exe` | the uninstaller that ships in the install folder and is what Apps & features runs |
| `dist/VPnGate-Setup-1.2.1.exe` | the installer, one file, carrying the folder above |

Useful switches on a built copy:

```
dist\VPnGate\VPnGate.exe --selftest     # open, wait for the page, exercise the API, exit
dist\VPnGate\VPnGate.exe --minimized     # start in the tray
dist\VPnGate\VPnGate.exe --uninstall     # remove this installation (asks first)
dist\VPnGate-Setup-1.2.1.exe --dry-run   # print the install plan, change nothing
```

### Releasing

Releases are built by GitHub Actions on any `v*` tag: it checks that the tag matches `vpngate/__init__.py`, builds the app, uninstaller and installer on `windows-latest`, packages a portable zip, writes `SHA256SUMS.txt`, and publishes the release using the notes in `docs/releases/<version>.md`. The running history of what changed in each release is in [CHANGELOG.md](CHANGELOG.md).

The Android APK is not built by that workflow. Build it locally and attach it to the published release:

```
JAVA_HOME=$PWD/android/.toolchain/jdk android/.toolchain/gradle-8.7/bin/gradle -p android :app:assembleDebug
git tag -a v1.2.1 -m "VPnGate 1.2.1"
git push origin main v1.2.1                      # the tag builds and publishes the Windows assets
cp android/app/build/outputs/apk/debug/app-debug.apk VPnGate-TV-1.2.0.apk
gh release upload v1.2.1 VPnGate-TV-1.2.0.apk --repo Killestro/vpngate-clients
```

### Building the TV app

The Google TV app is a separate Gradle build in `android/`. It needs a JDK 17 and an Android SDK with
platform 34 and build-tools 34.0.0, which can be a project-local, gitignored copy:

```
printf 'sdk.dir=%s\n' "$PWD/android/.toolchain/sdk" > android/local.properties

JAVA_HOME=$PWD/android/.toolchain/jdk \
  android/.toolchain/gradle-8.7/bin/gradle -p android \
  :app:assembleDebug :app:testDebugUnitTest

# the APK
android/app/build/outputs/apk/debug/app-debug.apk
```

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `vpncmd.exe not found`, `sevpnclient service: not installed` | Install SoftEther VPN Client 4.44 build 9807, then run `py -3 -m vpngate doctor`. Point `vpncmd_path` or `VPNGATE_VPNCMD` at the client's own `vpncmd.exe` — the System32 stub does not count |
| `vpncmd.exe` hangs for minutes | It hangs when its stdout is a real console. Run it through VPnGate, never straight from a shell |
| `no candidate node for JP` | Loosen the filters: lower `min_speed_mbps`, raise `max_sessions`, or `--refresh` the feed |
| `verification failed: adapter down` | The hub never gave a lease. Try another node; the relay is blacklisted automatically |
| Everything fails for a while | Every candidate was tried and blacklisted; wait out `blacklist_ttl` (15 minutes by default) or refresh for newer relays |
| `another vpngate process owns the tunnel` | A previous `--watch` is still running, or a stale lock was found. `vpngate status`, then `disconnect --force` if needed |
| IPv6 still works while connected | Expected unless you blocked it — see [DNS and IPv6](#dns-and-ipv6) |
| Blank or missing window | The WebView2 runtime is absent. Run `py -3 -m vpngate ui --web-only`, or install the Evergreen runtime |

The full log is at `%LOCALAPPDATA%\VPnGate\logs\vpngate.log` (installed) or `.vpngate/logs/vpngate.log` (source).

---

## Project layout

```
vpngate/            the application
  __main__.py       CLI: doctor, list, test, servers, connect, status, disconnect, leak, ui
  config.py         settings dataclass + config.json overlay
  state.py          JSON store, session record, log, TTL blacklist, instance lock
  feed.py           VPNGate CSV (+ mirror) joined with the HTML SoftEther-port table
  select.py         pure filters, rank(), pick(), country summary
  probe.py          concurrent TCP probe
  vpncmd.py         the only module that spawns vpncmd.exe
  softether.py      tunnel driver and OS-level verification
  leaks.py          DNS per adapter, IPv6 egress, block/unblock
  session.py        watchdog: checks, failover, refetch rounds
  api.py            the hub the window and tray drive
  desktop.py        WebView2 window, local control server, single instance
  tray.py           Win32 tray icon, native quick settings, toasts (ctypes)
  autostart.py      start with Windows (HKCU Run)
  setup.py          install / repair / uninstall: files, shortcuts, registry, firewall
  web/              the UI: index.html, app.css, app.js, logo.svg, flags/ (bundled country PNGs)
  gui.py            the original Tkinter window (ui --classic)
  traffic.py        per-adapter byte counters and rate meter
  updates.py        GitHub release lookup for the About panel
packaging/          build sources: build_exe.py, installer.py, uninstaller, icon generator
android/            Google TV app (Kotlin): engine/ (pure, unit-tested), session/, tunnel/, service/, UI
docs/               PLAN.md (design and milestones), progress.md (engineering log), releases/, android-tv.md
```

---

## Roadmap

- **Done** — headless CLI with region and latency selection, verified connect, watchdog with failover, DNS/IPv6 leak check.
- **Done** — WebView2 desktop client: tray with quick settings, Windows toasts, start with Windows, installer, repair, uninstaller.
- **Done** — country-pinned connects with fallback and switch notifications, sortable and self-refreshing relay feed, fastest-relay switching, country flags, collapsible navigation, theme colours, silent notifications, close-to-quit with graceful restore, tray status colours, and About inside Settings.
- **Done** — Google TV app in `android/`: relays page, verified connect, watchdog with failover, driven through OpenVPN for Android.
- **Next** — run the Android build on a real TV, then field-test it and attach the APK to the release.
- **Not planned for v1** — kill switch, a dedicated Windows service, multi-hop, WireGuard.

---

## Contributing

Issues and pull requests are welcome. Keep the core `vpngate/` package **standard library only**, never copy code from the GPL-licensed projects in `reference/`, and never parse localized `vpncmd` output — verify from the OS instead.

## Credits and legal

VPnGate is an independent client. It is **not affiliated with, endorsed by, or supported by** the VPN Gate Academic Experiment Project, the University of Tsukuba, or SoftEther Corporation, and it ships none of their software or branding.

- **VPN Gate** ([vpngate.net](https://www.vpngate.net/en/)) — the public relay network this app uses, an academic project at the University of Tsukuba. The relay list comes from their public CSV feed and host table, which their site offers for building third-party clients.
- **SoftEther VPN** ([softether.org](https://www.softether.org/)) — the tunnel engine, © SoftEther VPN Project, Apache License 2.0. VPnGate drives an existing installation through `vpncmd.exe`; it neither includes nor modifies SoftEther code.
- Bundled runtime components and their licenses: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**The relays are run by volunteers.** Each operator sets its own logging policy, and VPN Gate's anti-abuse policy allows connection logs held by its joint research partner to be disclosed to law enforcement. Assume the exit node can see the traffic that passes through it.

**Use it lawfully.** VPN use is restricted or illegal in some countries, and using a VPN can breach the terms of the services you reach through it. Both are your responsibility. The software is provided under the MIT license, without warranty of any kind, and you use it at your own risk.

**No telemetry.** The app contacts only `vpngate.net` (relay list), its jsDelivr mirror if the site is unreachable, a public-IP endpoint (`api.ipify.org`, `ifconfig.me`, `icanhazip.com`) to verify that traffic really leaves through the tunnel, and `api.github.com` when an update check runs. It has no analytics, no crash reporting and no accounts; settings and logs stay on your PC.

## License

[MIT](LICENSE) © 2026 Karan Shingare.
