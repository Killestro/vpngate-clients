# VPnGate TV — the Android build

A Google TV client for VPNGate, in `android/`. Same job as the Windows app — find a
working free relay, prove the tunnel works from the operating system, and switch
relays when the one in use dies — on a device with a remote control instead of a
mouse.

![status](https://img.shields.io/badge/status-built%2C%20not%20yet%20run%20on%20a%20TV-orange)

## Why it cannot be the same tunnel

Android has no system OpenVPN engine, and shipping one would mean a GPL native
core. The desktop client drives SoftEther through `vpncmd.exe`; on Android the
equivalent is **OpenVPN for Android** (`de.blinkt.openvpn`), which exposes a
documented external API for other apps. VPnGate TV drives that client:

| Need | Call on the client's API |
|---|---|
| Connect to one relay, per relay | `startVPN(inlineConfig)` — takes the `.ovpn` text, no files |
| Tear down | `disconnect()` |
| Ask the user for authorisation | `prepare(packageName)` → Intent to launch, null when already granted |
| Make Android show its VPN consent dialog | `prepareVPNService()` → Intent |

The AIDL contract in `app/src/main/aidl/de/blinkt/openvpn/api/` is an interface
declaration written for this project (transaction order matters); it contains no
code from the GPL client, in keeping with the rule in the README.

Everything above the tunnel seam — feed parsing, filtering, ranking, probing,
the blacklist, the `.ovpn` rewrite, the supervisor — is plain Kotlin in
`net.vpngate.tv.engine`, platform independent and unit-tested on the JVM.

## Features

### Overview
- State in one glance: Not connected / Connecting / Retrying / Connected / Stopped,
  coloured from the same palette as the desktop UI.
- One large **Connect** button: it is also the page's D-pad target, so the primary
  action is always one press from the rail.
- Relay, egress IP, measured latency and uptime as four numbers.
- IPv6 leak warning (see *What the TV build deliberately does not do*).
- Tail of the log, so a failure explains itself without leaving the page.

### Relays
- The feed as a focusable list, best score first: country, IP, port, speed,
  sessions, score, and latency.
- **Measure ping** probes the best 60 relays with real TCP handshakes to the port
  the app is about to use, filling rows in as results land, then re-ranks by
  measured latency. Probing all few thousand rows from a TV would be abusive.
- Centre on a row to connect to that relay directly; the page jumps to Overview so
  the connection can be watched. `SessionController.connectTo()` skips the
  selection sweep for that first attempt, then hands back to it on failover.

### Settings
- Preferred country, chosen from today's feed (a dialog list, never a text field).
- Minimum speed, max sessions, watchdog interval and failure threshold, each a
  button that cycles a short list.
- Switches: keep watching in the background, connect on launch, start on boot,
  warn about IPv6 leaks.
- **Clear blocked relays** — drops the failover blacklist immediately.

### Diagnostics
- **Run checks**: VPN transport up or down, physical network, the public IP read
  *through the VPN network*, and the resolvers the tunnel pushed.
- **Check IPv6 leak**: an IPv6 answer from the untunnelled network means traffic
  can bypass the tunnel.
- OpenVPN for Android: installed or not, with buttons to launch its authorisation
  Intent and Android's own VPN consent dialog.
- Disconnect now, and the log, newest first.

### Behaviour that carries over from the desktop client
- **Verification is not the tunnel app's opinion.** Connected means: the OS reports
  a `TRANSPORT_VPN` network, a public IPv4 could be read through *that* network,
  and it differs from the pre-connect baseline. VPNGate exits through a shared NAT,
  so the egress never matches the relay's own address — that is expected.
- **Watchdog and failover.** Every `watchdogIntervalSeconds` the same three facts
  are re-read; `watchdogFailures` consecutive failures blacklist the relay, tear it
  down and move to the next candidate. A sweep that runs dry refetches the feed
  (bounded by `refetchRounds`) and then stops with a reason instead of spinning.
- **Leaving the app is not disconnecting.** The tunnel lives in the OpenVPN client;
  the foreground service keeps watching, mirrors the state in an ongoing
  notification with a Disconnect action, and stops itself when there is nothing
  left to watch. `stayConnected` controls whether it runs in the background.
- **The feed cache keeps profiles.** The raw CSV and the port table are cached in
  `filesDir`, so a TV that wakes without internet still shows what it knows and
  connects as soon as the network returns.

## What the TV build deliberately does not do

| Desktop setting | On TV | Why |
|---|---|---|
| `block_ipv6` | replaced by *warn about IPv6 leaks* | The tunnel belongs to another app; this client cannot rewrite routes or firewall rules. It measures the leak instead of pretending to close it. |
| `vpncmd_path` | absent | There is no SoftEther client on Android; the backend is the OpenVPN app. |
| Tray icon, toasts, installer | absent | Not applicable. A leanback-only launcher entry, an app banner and a foreground notification take their place. |

## Architecture

```
app/src/main/java/net/vpngate/tv/
  engine/     pure Kotlin, no Android imports — and therefore unit-testable on a PC
    Server.kt       one relay row
    Feed.kt         CSV + HTML host table parsers, joined on IP
    Selector.kt     filter, rank, sort, country roster
    Probe.kt        concurrent TCP handshake, best of N
    Blacklist.kt    TTL blacklist with a persist hook
    Ovpn.kt         decode the feed's base64 profile, pin `remote` to the probed endpoint
    Settings.kt     the desktop knobs a TV needs
    Supervisor.kt   TunnelBackend / TunnelVerifier seams, and the connect-verify-watch loop
  data/       Prefs (SharedPreferences), feed cache (filesDir)
  net/        Http, Egress (per-Network public IP, DNS, IPv6)
  session/    AndroidVerifier (OS facts), SessionController (the one session)
  tunnel/     OpenVpnForAndroidBackend over the external API
  service/    TunnelWatchdogService (foreground), BootReceiver
  UI          MainActivity + one class per page, classic Views + ViewBinding
app/src/test/java/net/vpngate/tv/engine/   24 JVM tests for the engine and the supervisor
```

The UI is deliberately not Compose or the TV Material library: classic Views with
D-pad focus selectors keep the app small, keep it working on Android 5.0 (API 21)
TV boxes, and let one focusable row be the whole interaction for a relay.

## Build

The build needs a JDK 17 and an Android SDK with platform 34 and build-tools
34.0.0. They do not have to be installed system-wide; a project-local copy works
and is gitignored (`.toolchain/`, `local.properties`).

```
# once
printf 'sdk.dir=%s\n' "$PWD/android/.toolchain/sdk" > android/local.properties

# build the debug APK and run the engine tests
JAVA_HOME=$PWD/android/.toolchain/jdk \
  android/.toolchain/gradle-8.7/bin/gradle -p android \
  :app:assembleDebug :app:testDebugUnitTest

# install on a TV or emulator
android/.toolchain/sdk/platform-tools/adb install -r \
  android/app/build/outputs/apk/debug/app-debug.apk
```

## Try it on a PC: the Android TV emulator

No television is needed for a smoke test. The same SDK in `.toolchain/sdk` can install the
emulator and an Android TV system image (about 1.5 GB of downloads). The emulator needs hardware
virtualisation: WHPX / Hyper-V or AEHD on Windows, KVM on Linux.

```bash
export ANDROID_HOME=$PWD/android/.toolchain/sdk
SDKM=$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager
AVDM=$ANDROID_HOME/cmdline-tools/latest/bin/avdmanager

# 1. the emulator and a TV image (32-bit hosts: system-images;android-34;android-tv;x86)
yes | $SDKM --install "emulator" "system-images;android-34;android-tv;x86_64"

# 2. a TV-shaped virtual device
echo no | $AVDM create avd -n vpngate-tv \
  -k "system-images;android-34;android-tv;x86_64" -d tv_1080p

# 3. boot it
$ANDROID_HOME/emulator/emulator -avd vpngate-tv -no-snapshot &

# 4. install and open the app
$ANDROID_HOME/platform-tools/adb install -r android/app/build/outputs/apk/debug/app-debug.apk
$ANDROID_HOME/platform-tools/adb shell am start -n net.vpngate.tv/.MainActivity
```

The keyboard stands in for the remote: arrow keys are the D-pad, Enter is select, Escape is back —
the same focus path. To exercise the tunnel, install OpenVPN for Android in the image as well
(`adb install de.blinkt.openvpn.apk`, F-Droid); the plain `android-tv` image has no Play Store,
and `android-tv;google_apis` has one but wants a Google account.

A real set tests better than an emulator: **Settings → System → About → build number** seven times
enables developer options, then turn on **Network debugging** and `adb connect <tv-ip>:5555`. That is
where overscan, real remote focus and actual failover timing can be judged.

Emulator caveat: Android reports no VPN transport until a client is installed, and the modelled
network can answer the egress-IP checks differently from a television.

## What has been verified, and what has not

Verified on this machine:

- `:app:assembleDebug` produces `app-debug.apk`.
- `:app:testDebugUnitTest` passes 24 tests: feed parsing (quoted operators, the `*`
  terminator, dirty pings), port joining, filtering and ranking, TCP probing, the
  `.ovpn` rewrite, blacklist expiry, and the supervisor (skip a relay that will
  not connect, blacklist one that never verifies, fail over when the tunnel dies,
  a user stop leaving the tunnel up).

Not verified — no TV, emulator or Android device was available:

- The AIDL binding against a real OpenVPN for Android build, including the
  authorisation Intent and `startVPN` with an inline profile.
- Focus order on a real remote, overscan, and how the 10-foot layout looks on a
  television.
- Actual failover timing on a living-room network.
- The IPv6 leak measurement on a TV that has IPv6 at all.

Treat the app as buildable and unit-tested, not as field-tested.
