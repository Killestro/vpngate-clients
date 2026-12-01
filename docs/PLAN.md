# VPNGate Auto-Connect — Build Plan

A Windows PC app that finds a working free VPNGate server, connects to it, keeps it connected, and switches to another server when it dies. Phase 1 is a headless CLI you can actually run. UI and Android come after.

---

## 0. Bottom line

The tunnel engine is **the SoftEther VPN Client, driven by `vpncmd`** — not OpenVPN. The brain around it is a **Python 3.14 supervisor, standard library only**: no pip, no venv, no dependency rot.

That combination is much better than the earlier OpenVPN plan, for three concrete reasons:

1. **No OpenVPN install, no TAP driver dance.** The SoftEther client brings its own virtual adapter and runs as a Windows service, so "stay connected" survives our CLI exiting.
2. **It talks TLS on 443**, which is exactly the traffic restrictive networks are least likely to block.
3. **`vpncmd` is a first-class API**: create an account, point it at a host, connect, disconnect, query state — all scriptable, all documented in a 75 KB command reference we now have locally (`reference/docs/`).

The only cost: VPNGate's CSV gives OpenVPN profiles only, so **we no longer use the embedded `.ovpn` payloads at all** — which sidesteps a pile of problems (cipher/DCO mismatch, injected `redirect-gateway`, config sanitising). We keep the decode code anyway, because the `.ovpn` is still what a phone needs later.

---

## 1. What I verified (not assumptions)

I probed your machine and pulled the live feed while writing this.

### Your machine

| Item | Finding | Consequence |
|---|---|---|
| Python | 3.14.6 / `py` 3.14.8 | Supervisor language. Stdlib only. No upgrade needed. |
| SoftEther VPN Client | **half-installed**: `C:\Program Files\SoftEther VPN Client` still has `VPNGate.dat`, `vpn_client.config`, `vpnsetup_x64.exe` — but there is **no `sevpnclient` service**, and the adapter is a ghost | **M0 = clean reinstall.** Nothing works until then. |
| `vpncmd` | `C:\Windows\System32\vpncmd.exe` exists but answers *"VPN Command Line Tools is not Installed"* | It's the standalone stub without `hamcore.se2`. Use the client's own `vpncmd.exe` after install. |
| Virtual adapter | `ipconfig` shows **"Unknown adapter VPN - VPN Client"** with no IP | Stale leftover from the old install; delete it in M0. |
| OpenVPN / WireGuard | not installed | **No longer required.** The whole plan stopped needing them. |
| Node / Bun | 24.16 / 1.4.2 | For the Phase-2 UI, nothing else. |
| git / curl / unzip | 2.56 / present / present | Enough to bootstrap. |

### The live feed (`https://www.vpngate.net/api/iphone/`)

| Fact | Value |
|---|---|
| Servers right now | **96** |
| Countries right now | **9** — JP 39, KR 35, RU 13, TH 4, US/CA/NZ/VN 1 each |
| Payload | ~1.29 MB CSV, 99 lines |
| Empty configs | 0 |
| Rows with `Ping` = the literal string `-` | **1** (crashes a naive `int()`) |

### The thing the CSV does **not** give you

The CSV has no column for the SoftEther listener port — it only describes OpenVPN endpoints. The SoftEther port lives **only in the HTML host table** (`https://www.vpngate.net/en/`), as text like `TCP: 443` / `UDP: Supported`, on the same row as each server's `do_openvpn.aspx` link.

Verified against today's page: it contains **97** `do_openvpn.aspx` rows and SoftEther ports of `443` (with `UDP: Supported` on some). The plugin's own list source (`list-server-tmp-2.vpngate.net/vpngate.asmx`, per its `xmlrpc.config`) is **dead** — it 302s to a notice page — so the HTML table is the only place these ports exist.

So `feed.py` must fetch **two** sources and join them on IP:

- CSV → metadata, country, score, ping, speed, sessions.
- HTML → **SoftEther TCP port** per IP (fall back to `443` when a row can't be matched).

This is the single most important correction to the earlier plan, and the reason `hoang-rio/vpn-gate-openvpn-udp` is the most valuable repo we downloaded: it already does exactly this join.

### VPNGate's SoftEther credentials

Widely documented and consistent across sources: virtual Hub **`VPNGATE`**, username **`vpn`**, password **`vpn`**, standard (password) auth. Some nodes also accept anonymous auth, so the driver falls back to `AccountAnonymousSet` if password auth is refused.

### Runtime we will actually run

`reference/installers/vpngate-client.zip` (68.7 MB, from `download.vpngate.jp`, dated today) contains:

- `vpngate-client-v4.44-9807-rtm-2025.04.16.exe` — the SoftEther VPN Client **4.44 build 9807** installer
- `VpnGatePlugin_x64.dll` / `x86.dll` — the VPNGate server-list plugin
- `VPNGate.dat`, `VPNGate.db`, `License.txt`

---

## 2. Architecture

```
 ┌──────────────┐   ┌──────────────┐   ┌───────────────┐   ┌──────────────┐
 │  discover    │→→ │   select     │→→ │   connect     │→→ │   verify     │
 │ CSV + HTML   │   │ filter/rank  │   │ vpncmd +      │   │ egress IP == │
 │ join on IP   │   │ TCP probe    │   │ SoftEther svc │   │ server IP?   │
 └──────────────┘   └──────────────┘   └───────────────┘   └──────┬───────┘
        ↑                    ↑                  ↑                 │
        │                    │                  │            fail │
        │              ┌─────┴──────┐    ┌──────┴───────┐         │
        └──────────────│ blacklist  │←←←←│  watchdog    │←←←←─────┘
           refetch     │  + backoff │    │ adapter+IP   │
                       └────────────┘    └──────────────┘
```

```python
vpngate/
  __main__.py     CLI parsing, wiring, exit codes
  feed.py         fetch CSV (+ mirror fallback) and HTML; join on IP → Server objects
  select.py       filters, scoring, region grouping, blacklist (pure functions)
  probe.py        ThreadPoolExecutor TCP probe of the SoftEther port, min-of-3
  vpncmd.py       the only module that spawns vpncmd: run(cmd) → (rc, stdout), timeouts
  softether.py    TunnelDriver: NIC + account lifecycle, connect/disconnect/switch
  session.py      connect → verify → watchdog → switch state machine   (M7, built)
  leaks.py        DNS-per-adapter + UDP DNS client, IPv6 egress probe, block/unblock (M6, built)
  netutil.py      egress-IP lookup (v4/v6), adapter IPv4 read, admin check, self-elevate
  state.py        blacklist w/ TTL, feed cache w/ TTL, structured log
  config.py       settings file (preferred countries, exclusions, timeouts)
```

**Two rules that keep the later UI and the Android app cheap:**

- `softether.py` knows nothing about countries; `select.py` knows nothing about processes or `vpncmd`.
- Everything tunnel-specific hides behind one seam, already proven necessary for mobile:

```python
class TunnelDriver(Protocol):
    def start(self, server: Server) -> None: ...   # connect to this server
    def stop(self) -> None: ...                    # idempotent teardown
    def state(self) -> str: ...                    # connecting | connected | failed
```

On PC, `SoftEtherDriver` implements it with `vpncmd`. On Android it becomes an AIDL call or an intent. The brain does not move.

---

## 3. Selecting a server (latency + region + manual)

Deliberately explainable, in this order:

1. **Filter** — country matches (if asked), speed ≥ 3 Mbps, sessions < 200, IP not blacklisted, SoftEther port known.
2. **Probe** — TCP connect to `IP:softether_port`, 3 attempts, keep the minimum; 1.5 s timeout; 24 workers. Probes are real because the port we probe is the port we will use.
3. **Rank** — measured latency first; small bonus for port 443; tie-break on fewer sessions, then higher score.
4. **Manual override** — `--server <n|ip>` or an interactive numbered table skips 1–3 entirely. Manual must be first-class, not a debug flag: on a bad day the human knows better than the probe.

Feed `Ping` is a historical average from VPNGate's own vantage point and is sometimes `-`, so it is used **only** as a tiebreaker when probing is impossible (e.g. all probes timed out). Measured latency wins.

---

## 4. The connect lifecycle (this is the core)

One reusable account, retargeted each time — no create/delete churn:

1. **Preflight** (`vpngate doctor`): client service running, `vpncmd.exe` present, a virtual NIC exists, admin rights.
2. **Ensure NIC** once: `NicCreate VPN` (idempotent — check `NicList` first). This is the only step that really needs Administrator.
3. **Ensure account** once: `AccountCreate autovpn /SERVER:<ip>:<port> /HUB:VPNGATE /USERNAME:vpn /NICNAME:VPN`, then `AccountPasswordSet autovpn /PASSWORD:vpn /TYPE:standard` (fallback `AccountAnonymousSet`).
4. **Per-connection**: `AccountSet autovpn /SERVER:<ip>:<port> /HUB:VPNGATE` → `AccountConnect autovpn`. Retargeting is one call and keeps credentials, which is exactly why we do it this way.
5. **Let SoftEther retry, not us**: `AccountRetrySet autovpn /NUM:0 /INTERVAL:5` so a transient drop is healed by the service in seconds without our process doing anything. Our supervisor only intervenes when *verification* fails.
6. **Detect connected — from the OS, not from text.** `AccountStatusGet` output is a **localized table** (`接続完了` on a Japanese install, `Connected` on English). Parsing that string is a bug waiting to happen. Instead poll two language-proof facts: the virtual adapter has an IPv4 address, and the egress IP equals the server IP. Those are true only when the tunnel really works.
7. **Verify egress**: fetch a public-IP endpoint (two providers, 3 s each). Equal to the server IP → verified. Mismatch → teardown, blacklist, next.
8. **Watchdog** every 10 s: adapter still has an IP, egress still equal. Two consecutive failures → `AccountDisconnect`, blacklist for 15 min, `AccountSet` to the next candidate, connect.
9. **Exhausted candidates** → refetch both sources (the list churns fast), reset the sweep, cap total attempts, then exit with a clear reason instead of spinning forever.
10. **Teardown** is idempotent: `AccountDisconnect`, then optionally `AccountDelete`. Never `taskkill` by image name — the service is shared and a name match can hit unrelated work.

`AccountStatusHide` is called once so connecting never pops a SoftEther GUI window, and `--disable-dco`/OpenVPN flags are gone for good.

---

## 5. Full tunnel + DNS — answered by M1 (2026-11-27)

**VPNGATE pushes a full tunnel. No route fixups are needed.** Measured on a manual connection to
`219.100.37.31:443`: the adapter got a DHCP lease (`10.234.187.118`, metric 1), `0.0.0.0/0` moved to
`10.234.254.254` via `VPN - VPN Client`, and DNS was pushed (`10.234.254.254`, `8.8.8.8`).

**The egress IP does not equal the server IP.** VPNGate exits through a shared NAT pool
(`public-nat-02.vpngate.v4.open.ad.jp`: `219.100.37.31` exited as `219.100.37.234`). Verification is
therefore: adapter has a routable IPv4 **and** the lowest-metric default route is the adapter **and**
egress IPv4 differs from the pre-connect baseline. "Egress == server" is reported, never required.

One teardown quirk: `AccountDisconnect` can remove the physical adapter's IPv4 default gateway (IPv6
keeps working, so it looks fine). `netutil.ensure_default_route()` detects it and renews DHCP.

M6 therefore reduces to a **leak check** (DNS resolution order, IPv6), not routing. The fallback below
was not needed and is kept for reference only — what the driver would do if a future build stopped
pushing routes:

- pin the server's own IP to the **physical** gateway (so the tunnel's TLS connection doesn't try to go through itself),
- add `0.0.0.0/0` via the adapter's gateway with a low metric,
- set DNS on the adapter to a public resolver, and raise the physical adapter's interface metric so the VPN's DNS wins.

All of that is recorded before it is applied, and reversed on disconnect, so "disconnecting restores the machine" stays true. If Windows' behaviour here turns out to be stubborn, the fallback is `netsh`-based route manipulation with a saved/restored snapshot — still inside the driver, so nothing above it changes.

### M6 answer (2026-11-27) — measured

`vpngate leak` on a verified JP session:

| Check | Result |
|---|---|
| DNS | **Clean.** The hub pushed `10.233.254.254` + `8.8.8.8`; both answered a direct UDP A query. The ISP resolver `192.168.1.1` still replies (the on-link route survives) but is not the lowest-metric resolver, so Windows does not use it. |
| IPv6 | **Leaks, confirmed.** While the IPv4 default route was the tunnel, `https://api6.ipify.org` returned the Wi-Fi global address `2401:4900:8fcb:…`. SoftEther 4.44 pushes no IPv6. |

**Decision:** no DNS work; IPv6 is an accepted limitation with an **opt-in** fix. `--block-ipv6`
(`connect` or `leak`) disables the `ms_tcpip6` binding on physical adapters that hold a global address,
records them in `session.json`, and `disconnect` / `leak --unblock-ipv6` reverses it. It needs
Administrator and is never implicit: the change outlives our process, so a crash would otherwise
leave IPv6 off. Killing the IPv6 path for good is the kill-switch item, still out of v1.

---

## 6. Elevation

Creating the NIC, editing routes and talking to the client service want Administrator.

- Detect with `ctypes` `IsUserAnAdmin`.
- If not elevated, **self-elevate** via `ShellExecuteW(None, "runas", sys.executable, args, None, 1)` and exit the unprivileged process → the user gets one UAC prompt and that's it.
- Keep the check in exactly one place, and fail with a plain sentence when the user declines: no wrapper scripts, no silent retries.

Because the tunnel lives in a **service**, closing our terminal (or the future UI) does not drop the connection unless we say so. That asymmetry is a feature, and the reason `disconnect` must be its own explicit command.

---

## 7. CLI surface for phase 1

```
vpngate doctor                       # preflight: service, vpncmd, NIC, admin, feed reachability
vpngate list    [--country JP] [--limit 15] [--sort latency|score|sessions] [--json]
vpngate test    [--country JP] [--top 20]     # probe and print a latency table
vpngate connect [--country JP | --fastest | --server <n|ip>] [--interactive]
                [--watch] [--block-ipv6]   # --watch = stay connected, fail over by itself
vpngate status                        # server, country, uptime, egress, verified?, watchdog, failovers
vpngate leak [--json] [--block-ipv6|--unblock-ipv6]   # DNS + IPv6 leak check, exit 1 on a leak
vpngate disconnect [--force]           # idempotent; also reverses routes/DNS/IPv6 we added
vpngate servers --refresh              # force a feed refetch, show cache age
```

`connect` runs in the foreground and streams one changing status line:

```
→ 24 JP nodes, probing … ✓ 18 reachable
→ 219.100.37.83:443  18 ms  (score 1.2M, 34 sessions)
→ connecting … adapter up (10.211.254.254)
→ CONNECTED via JP, egress 219.100.37.83 verified — watching
```

`--interactive` prints the top N with numbers and lets you type one. Manual and automatic are the same code path with a different candidate list; only the UI differs.

---

## 8. Milestones

| # | Milestone | Done when |
|---|---|---|
| **M0** | Clean install: run `vpngate-client-v4.44-9807-rtm-2025.04.16.exe`; delete the ghost `VPN - VPN Client` adapter; confirm the `sevpnclient` service is running | The client's own `vpncmd` answers `NicList` / `AccountList` without error |
| **M1** | `vpngate doctor` + **one manual connection by hand** | Egress IP equals the server IP for one JP node, and §5's route question is answered |
| **M2** | `feed.py` (CSV + **HTML port join**) + `vpngate list` | 96 nodes listed with SoftEther ports; the `-` ping row is handled; a missing HTML row falls back to 443 |
| **M3** | `probe.py` + `vpngate test` | 20 nodes probed concurrently under ~10 s, sorted table |
| **M4** | `softether.py` driver + `connect --server` | Connect/disconnect repeatable 5× in a row with no leftover adapter state |
| **M5** | Auto-select by country + latency, with egress verification | One command, no interaction, verified |
| **M6** | Full tunnel + DNS + leak check | Traffic exits via the node; no ISP DNS answers while connected — **DONE 2026-11-27** (DNS clean, IPv6 leak measured, opt-in block) |
| **M7** | Watchdog, failover, blacklist, `status`/`disconnect`, config file, log file | Kill the tunnel mid-session; it comes back on a *different* node by itself — **DONE 2026-11-27** (19 s, different node) |
| **M8** | UI | **DONE 2026-11-28** — Tkinter window (`vpngate/gui.py` + `traffic.py`), `py -3 -m vpngate ui`; see progress.md |

M1 is the risky one and it is deliberately the smallest: everything after it is ordinary Python. M5–M7 is where the "feels like a real VPN app" lives.

### Definition of done for v1

- One command connects to the best node in a chosen country, unattended.
- Egress IP is *verified*, not assumed.
- A dead node is detected within ~20 s and replaced automatically.
- Disconnecting restores routing and DNS exactly.
- Every decision is in a log file you can read afterwards.

---

## 9. Risk register

| Risk | Impact | Mitigation |
|---|---|---|
| Client install is broken / ghost adapter | Blocks everything | M0 is a clean reinstall; `doctor` checks service + NIC + `vpncmd` before anything else |
| `vpncmd` output is localized | String parsing breaks on non-English Windows | Never parse status text; use adapter IP + egress IP as truth |
| SoftEther port missing from CSV | Can't connect to those nodes | HTML join, fall back to 443, else skip the node |
| Default route not hijacked by VPNGATE | "Connected" but traffic bypasses the tunnel | §5 test in M1; explicit route + metric if needed; always verify egress |
| SoftEther hub rejects auth | No connection at all | `vpn/vpn` standard first, `AccountAnonymousSet` fallback |
| One NIC, one account, concurrent use | State collisions if two instances run | Single-instance lock file (`.vpngate/lock.json`, PID liveness via `OpenProcess`); `AccountSet` is cheap, the NIC is shared |
| IPv6 bypasses the IPv4 tunnel (measured) | Traffic (and DNS over IPv6) can escape | `vpngate leak` reports it; opt-in `--block-ipv6` records and reverses adapter bindings; kill switch later |
| VPNGate throttles / bans aggressive clients | Sudden 100% failure | 15-min blacklist, exponential backoff, polite probing (24 workers max), feed cache TTL |
| Free volunteer exit nodes are untrusted | The operator can see your traffic | Say it in the README and UI; keep the kill-switch on the roadmap; not for banking/logins |
| Nodes vanish mid-session | Stall | `AccountRetrySet` heals transient drops; watchdog+`AccountSet` handles the rest |

---

## 10. Phase 2: the PC UI (sketch only, don't build yet)

The core is a state machine with a `TunnelDriver` seam, so the UI is a shell:

- **Tray app + small window** (Tauri or pywin32): country picker, latency-sorted list, Connect/Disconnect, live state, verified egress IP, log tail.
- Because connecting is a `vpncmd` call into a service, the UI can be **unprivileged for browsing** and elevate only for connect — the pattern `kurojs/ovpngate` uses and the one users expect.
- The daemon/CLI split (`connect -d`, `status`, `logs -f`) is worth keeping for both the UI and scripting; `davegallant/vpngate` is the reference shape.

Not in v1: kill-switch, Windows service of our own, auto-start at login, multi-hop, WireGuard.

---

## 11. Phase 3: Mobile (Android / iOS)

Unchanged in substance, and *easier* now: the brain (fetch → rank → retry → blacklist) is pure Python-shaped logic with no dependency on `vpncmd`.

The one thing to keep doing **now**, in v1:

1. `TunnelDriver` seam — no paths, PIDs or `vpncmd` calls outside `softether.py`.
2. Ranking and retry as pure functions over plain data.
3. **Keep decoding the `.ovpn` payload** even though the PC no longer uses it. It is exactly what a phone needs:

| Path | Effort | Verdict |
|---|---|---|
| **A.** Existing client + manual `.ovpn` import | ~zero | Works today; no auto-select, no retry. |
| **B.** Android controller app over **OpenVPN for Android's AIDL** (`de.blinkt.openvpn`, `startVPN(String inlineconfig)`) | low | **Recommended.** VPNGate configs are fully inline, so the string drops straight in. That client's README states AIDL use is *not* covered by its GPL, so our app stays ours. |
| **C.** Embed an OpenVPN core (VpnService + JNI / fork ics-openvpn) | high | Only for a white-label product. |
| **D.** iOS custom app (NetworkExtension packet tunnel) | very high | Manual import now; a custom app needs a paid account *and* App Review 5.4 wants an organization publisher. |

SoftEther gives us nothing on mobile: there is no cross-app control channel there, and no documented client API to drive. So mobile = OpenVPN profile + AIDL, and the retry loop lives in our app (status via `IOpenVPNStatusCallback`, same watchdog design, different transport).

Constraints that will bite: Doze kills background loops (foreground service), only one `VpnService` tunnel at a time, and no root needed — but always-on VPN can fight us for control.

---

## 12. Reference library (`reference/`)

Everything downloaded this round, indexed with licenses and "what we take" in `reference/README.md`. Summary:

| Source | License | Why it's here |
|---|---|---|
| `hoang-rio/vpn-gate-openvpn-udp` | MIT | **The HTML→SoftEther-port extraction**, L2TP/SSTP flags, config cache keyed by `ip_proto_port` |
| `sjakthol/vpngate-client`, `sinspired/VpngateClient`, `dzianisv/vpngate-client` | MIT | The original probe→connect→"try the next one" loop; the "stable 5 min → keep" list; netns leak-proofing mindset |
| `GeorgeXie2333/vpngate-list-mirror` | MIT | Canonical CSV hardening (`Ping == "-"`), config validation, and a **fallback feed** when vpngate.net is down |
| `hook-s3c/vpngate-automator` | MIT | Keep-alive/firewall handling |
| `davegallant/vpngate` | **GPL-3** | Closest PC prior art: the CLI surface and daemon/supervisor split — *ideas only, no code* |
| `AshSmbatyan/vpngate-ovpn-parser` | **GPL-3** | Sanity check only — *no code* |
| `kurojs/ovpngate` | none | UX ideas: unprivileged browse, elevated connect, cancel-in-flight |
| `lcabral37/ai-vpngate-gui` | none | Phase-2 tray reference |
| `reference/docs/softether-vpncmd-client-reference.*` | — | **The command reference we code against** (§6.5, all `Account*`/`Nic*` commands) |
| `reference/samples/` | — | Live CSV + live HTML host table, the two dirty inputs |
| `reference/installers/vpngate-client.zip` | — | SoftEther VPN Client 4.44 build 9807 + VPNGate plugin, ready to install |

Two rules: GPL-3 repos are read for behaviour, never copied; unlicensed repos are read-only. The plan's CLI deliberately resembles `davegallant/vpngate` because that is the shape people already know.

---

## 13. Decisions to lock in now

1. **Tunnel: SoftEther VPN Client via `vpncmd`.** No OpenVPN, no TAP driver, TLS on 443.
2. **Supervisor: Python 3.14, stdlib only.** Nothing to install, nothing to rot.
3. **One reusable account, retargeted with `AccountSet`** — no account churn, credentials survive.
4. **Never parse `vpncmd` status text.** Connected means "adapter has an IP *and* egress IP equals the server IP".
5. **Verify egress on every connect**, and re-verify while connected.
6. **Full tunnel is verified, not assumed** (§5) — and whatever we change is reversed on disconnect.
7. **Manual selection is a first-class path**, not a debug flag.
8. **`TunnelDriver` seam** so PC UI and Android reuse the brain instead of forking it.
9. **Keep decoding the `.ovpn`** even though the PC path no longer needs it; the phone does.
10. **Foreground CLI for v1**; the daemon/tray split arrives with the UI.

### Assumptions

- Windows 10/11 x64, and you're fine running the official VPNGate-packaged SoftEther client installer (one UAC prompt) — it is the runtime this whole plan depends on.
- "Lowest latency" means measured from *your* machine, scoped to a country you pick.
- One active connection at a time; multi-hop and kill-switch are later.
