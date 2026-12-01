# progress.md — working log for the next agent

**Updated:** 2026-11-30 (M9 done: Windows desktop client — WebView2 UI, tray icon + quick settings, toasts, start with Windows, installer and uninstaller)
**Previous:** 2026-11-28 (M8 done: Tkinter desktop UI with live traffic, latency check, settings and diagnostics)
**Before that:** 2026-11-27 (M6 + M7 done and verified; Phase 1 complete; pretty CLI output)
**Plan of record:** [`PLAN.md`](PLAN.md) — read §0–§8 before touching code.
**Reference index:** [`../reference/README.md`](../reference/README.md)

---

## Where we are

| Milestone | State | Notes |
|---|---|---|
| **M0** clean install | **DONE 2026-11-27** | Installed 4.44 build 9807 silently; `sevpnclient` = Running; the client's own `vpncmd.exe` works. NIC `VPN` exists and Windows shows it as `VPN - VPN Client` (MAC `5E-B4-32-7E-52-A9`). |
| **M1** doctor + one manual connect | **DONE 2026-11-27** | `doctor` exit 0. Manual connect to `219.100.37.31:443` answered plan §5: **VPNGate pushes a full tunnel** (see below). |
| **M2** feed + list | **DONE** | `vpngate/feed.py`, `vpngate/select.py`, `vpngate list` / `servers`. |
| **M3** probe + test | **DONE** | `vpngate/probe.py`, `vpngate test`. |
| **M4** SoftEther driver + connect | **DONE 2026-11-27** | `SoftEtherDriver` + `connect --server`, `status`, `disconnect`. **5/5 connect→verify→disconnect cycles clean**, host network restored every time. |
| **M5** auto-select + egress verify | **DONE 2026-11-27** | `connect --country JP` / `--fastest` / `--interactive`: filter → probe → rank → connect, verify, blacklist + next. Verified live. |
| **M6** DNS + leak check | **DONE 2026-11-27** | `vpngate leak`: DNS is clean; IPv6 leaked. **Fixed 2026-11-28**: containment is on by default (firewall rule), reversed by `disconnect`. |
| **M7** watchdog/failover/blacklist/status | **DONE 2026-11-27** | `connect --watch`, `vpngate/session.py`, single-instance lock. Killed a live tunnel: back on a **different** node in 19 s. |
| **M8** desktop UI | **DONE 2026-11-28** | `vpngate/gui.py` (Tkinter) + `vpngate/traffic.py`; now `py -3 -m vpngate ui --classic`. Live-verified: connect, traffic, disconnect, watch+stop. |
| **M9** Windows desktop client | **DONE 2026-11-30** | `vpngate/desktop.py` + `api.py` + `tray.py` + `autostart.py` + `setup.py` + `web/`; `dist/VPnGate/VPnGate.exe` and `dist/VPnGate-Setup-1.0.0.exe`. Live-verified: window, API, tray, connect, disconnect, install, uninstall. |

---

## M1 answers (plan §5) — measured, not assumed

Manual session on `219.100.37.31:443`, hub `VPNGATE`, user/pass `vpn`/`vpn`, NIC `VPN`:

| Question | Answer |
|---|---|
| Did the adapter get an address? | **Yes** — `10.234.187.118`, DHCP, interface metric **1**. |
| Default route via the adapter? | **Yes** — `0.0.0.0/0` → `10.234.254.254` on `VPN - VPN Client`, metric 1, and the Wi-Fi route disappears. |
| DNS? | **Pushed** — adapter DNS `10.234.254.254`, `8.8.8.8`. |
| Does egress IP equal the server IP? | **No, and it usually won't.** `219.100.37.31` exited as `219.100.37.234` = `public-nat-02.vpngate.v4.open.ad.jp` (AS36599 SoftEther). VPNGate exits through a **shared NAT pool**. |

**Consequences locked into the code:**

- **Full tunnel needs no route/DNS fixups.** M6 is now only a leak check, not a routing project.
- **"Egress IP == server IP" was the wrong verification rule.** `softether.Verification.ok` now means:
  adapter has a non-link-local IPv4 **and** the lowest-metric default route is our adapter **and**
  egress IPv4 differs from the pre-connect baseline. Whether egress equals the server is reported,
  never required.
- **`AccountDisconnect` can drop the physical adapter's IPv4 default gateway** (seen once in the
  first manual teardown, and again in cycle 2 of the 5× test: IPv6 kept working, IPv4 had no gateway).
  `netutil.ensure_default_route()` detects "no non-VPN default route" and runs `ipconfig /renew <alias>`;
  it restored the route automatically in cycle 2. `disconnect` prints a warning only if that fails.

## M4 verified on this machine (2026-11-27)

```
py -3 -m vpngate connect --server 1 --country JP     # 219.100.37.83:443 -> adapter 10.238.196.105, egress 219.100.37.238
py -3 -m vpngate status [--json]
py -3 -m vpngate disconnect
```

- **5 cycles, 5 different JP nodes**: every one got a 10.x lease, default route on the VPN adapter,
  egress changed from the `106.215.178.241` baseline. After each `disconnect`: egress back to
  `106.215.178.241`, default route back on `Wi-Fi`, NIC disconnected, `doctor` still exit 0.
- `disconnect` is idempotent (second call exits 0, `AccountDisconnect` rc=37 is tolerated).
- `--server` accepts a **number** from the candidate table, a bare **IP** (port looked up in the feed,
  else 443), or **ip:port**.
- **Failure path**: `connect --server 192.0.2.1:443` (TEST-NET) reached a verdict in **56 s**,
  logged `verification failed: adapter down`, tore down cleanly, blacklisted the IP for 15 min and exited 1.
- Account/NIC preflight is idempotent: the account `autovpn` and NIC `VPN` were created once and are
  retargeted with `AccountSet` on every connect.

## M5 verified on this machine (2026-11-27)

- `connect --country JP` → `36 node(s) for JP; probing the best 15 ... 14/15 reachable`, ranked by
  **measured** latency, picked `153.151.191.71:1510` (129 ms, not port 443), verified, exit 0.
- `connect --fastest` → probes across all countries (78 candidates), same node, verified.
- `connect --interactive --country KR` → 13/15 reachable, printed the numbered latency table,
  `2` → `221.153.110.220:995`, verified (egress `218.147.168.9`, a DIFFERENT /16 from the relay —
  the shared NAT pool is not even per-subnet, so never infer anything from the egress prefix).
- After each session: egress back to `106.215.178.241`; cycle 2's teardown again lost the Wi-Fi route
  and `ensure_default_route()` renewed DHCP automatically.
- Selection order is `filter → sort_by(score)[:--top] → probe → rank`; `rank()` puts measured latency
  first, so a fast node on a non-443 port can beat a slower 443 one (as above).
- On connect failure the IP is blacklisted and the next ranked node is tried, up to
  `connect_attempts` (default 3, `--attempts` overrides). Every attempt is in the log file.

## M6 measured on this machine (2026-11-27)

`py -3 -m vpngate leak` while connected to `219.100.37.6:443`:

| Question | Answer |
|---|---|
| Did the tunnel push DNS? | **Yes** — adapter `VPN - VPN Client` held `10.233.254.254` + `8.8.8.8`; both answered a real UDP A query (198 / 205 ms) |
| Does the ISP resolver answer while connected? | **Yes, directly** — `192.168.1.1` replies in ~2-8 ms on `Wi-Fi` (the on-link route survives). *Reachable is not used*: the lowest-metric adapter with DNS is the tunnel, which is what Windows queries. |
| IPv6 leak? | **YES, confirmed** — while the IPv4 default route was the tunnel, `https://api6.ipify.org` still returned the Wi-Fi address `2401:4900:8fcb:...`. SoftEther 4.44 pushes no IPv6, so all IPv6 leaves outside the tunnel. |

**Decision:** DNS needs no change; IPv6 is documented as an accepted limitation with an **opt-in**
mitigation, not a silent one.

- `vpngate leak` reports it, exit 1 on any leak (`--json` for machines).
- `vpngate connect … --block-ipv6` (or `vpngate leak --block-ipv6`) runs
  `Disable-NetAdapterBinding -ComponentID ms_tcpip6` on the physical adapters that hold a global
  address, records them in `session.json: ipv6_blocked`, and `disconnect` / `leak --unblock-ipv6`
  re-enable them. Config knob: `block_ipv6` (default **false**).
- It needs Administrator. **Not executed end-to-end here** (this session is not elevated): the
  no-admin path was tested and fails with a clear message instead of touching the machine. Test it
  once from an elevated shell before shipping it.
- Why opt-in: disabling IPv6 on a physical adapter survives our process dying, so it must never be
  something a plain `connect` does behind the user's back.

`leak` also sends its own UDP DNS queries (RFC 1035, A records, no dnspython) and lists the
resolvers per adapter, so "which DNS answered" is measured rather than guessed.

## M7 verified on this machine (2026-11-27)

`py -3 -m vpngate connect --country JP --top 8 --watch` then, mid-session,
`AccountDisconnect` through the driver (a node dropping the tunnel):

```
13:12:59 WARN  watchdog: check 1/2 failed: adapter down | egress unknown | default route via 'Wi-Fi'
13:13:10 WARN  watchdog: check 2/2 failed: adapter down | egress 106.215.178.241
13:13:11 WARN  watchdog: dropped 219.100.37.168; failover #1
13:13:18 INFO  tunnel: verified: adapter 10.234.187.118 | egress 219.100.37.234 | baseline 106.215.178.241
```

- **19 s from first bad check to a verified session on a different node**, `baseline_ip` unchanged.
- `status` showed `watchdog: running (pid …, watch) | failovers: 1` while it ran.
- `disconnect` **refuses** while a watcher owns the tunnel (it would just reconnect); `--force` overrides.
- Single-instance lock: second `connect` gets "another vpngate process owns the tunnel", no NIC fight.
- After the session: `disconnect`, egress back to `106.215.178.241`, default route back on `Wi-Fi`,
  `doctor` exit 0.

Two fixes fell out of the live test:

1. **`connect --watch > file` printed nothing** — Python block-buffers a redirected stdout, so the
   file stayed empty until exit. `_console_setup()` now sets `line_buffering=True` on stdout/stderr.
2. **Baseline on re-connect** — `connect` on a host that already has a tunnel used to record the
   tunnel's own egress as the baseline. It now reuses `session.json: baseline_ip` while the adapter
   is up (verified: reconnect kept `106.215.178.241` while egress was `219.100.37.234`), and the
   driver tears the live session down before retargeting the account.

## What exists now

```
vpngate/
  __main__.py    CLI: doctor, list, test, servers, connect (auto/manual/watch),
                 status, disconnect, leak
  config.py      Settings dataclass, JSON overlay at .vpngate/config.json, state paths
  state.py       JSON Store, Session record, Log (.vpngate/logs/vpngate.log), TTL Blacklist
  feed.py        CSV parse + HTML SoftEther-port parse + join + cache             (M2)
  select.py      pure filters, rank(), sort_by(), country_summary(), pick()       (M2)
  probe.py       concurrent TCP probe, min of N, no third-party deps              (M3)
  netutil.py     is_admin, self_elevate, egress_ip (v4/v6), adapter_ipv4,
                 default_routes, ensure_default_route (DHCP renew), ps_json
  vpncmd.py      vpncmd.exe locator + one-command-per-process runner
  softether.py   TunnelDriver Protocol, doctor(), Verification, SoftEtherDriver   (M4)
  leaks.py       DNS-per-adapter, UDP DNS client, IPv6 egress probe, block/unblock (M6)
  session.py     Supervisor: watch loop, failover, refetch rounds, session.json  (M7)
  gui.py         Tkinter window: status + traffic, servers/latency, settings,
                 diagnostics; worker threads + a queue, never Tk from a thread (M8)
  traffic.py     iphlpapi GetIfTable counters (ctypes) + RateMeter for the graph (M8)
  ui.py          ANSI colour, ASCII panels/badges, live status line (TTY only)
```

Runtime: Python 3.14.8, **standard library only**. No venv, no pip, nothing to install.

## How to run

```
py -3 -m vpngate ui                      # desktop window (M8)
py -3 -m vpngate doctor
py -3 -m vpngate servers                 # feed health + per-country counts
py -3 -m vpngate list --country JP --limit 10
py -3 -m vpngate list --sort latency --json
py -3 -m vpngate test --country JP --top 10
py -3 -m vpngate connect --country JP    # auto: probe, rank, connect, verify (M5)
py -3 -m vpngate connect --fastest       # same, with no country preference
py -3 -m vpngate connect --interactive --country KR   # probed table, pick by number
py -3 -m vpngate connect --server 1 --country JP      # manual number / IP / ip:port (M4)
py -3 -m vpngate connect --country JP --watch   # stay connected: failover + blacklist (M7)
py -3 -m vpngate status                  # state, endpoint, uptime, adapter, egress, verified,
                                         # failovers + watchdog pid
py -3 -m vpngate status --watch          # live status panel until Ctrl+C
py -3 -m vpngate leak [--json]           # DNS + IPv6 leak check, exit 1 on a leak (M6)
py -3 -m vpngate leak --block-ipv6       # opt-in, needs Administrator; reversed on disconnect
py -3 -m vpngate leak --unblock-ipv6     # put IPv6 back if a session left it off
py -3 -m vpngate disconnect [--force]    # idempotent; restores route, IPv6 bindings, session
```

State lives in `.vpngate/` (gitignored): `feed-cache.json`, `blacklist.json`, `session.json`,
`config.json`, `lock.json` (who owns the tunnel), `logs/vpngate.log`. `VPNGATE_HOME` overrides the
folder; feed cache TTL is `feed_ttl` (600 s). Knobs: `connect_timeout` (45 s), `verify_attempts` (3),
`watchdog_interval` (10 s), `watchdog_failures` (2), `refetch_rounds` (2), `block_ipv6` (false).

`.vpngate/m1-connect.py` is the throwaway M1 by-hand script (create account → connect → print
adapter/route/DNS facts). Keep it as a diagnostic; `connect` does not use it.

## Facts worth not rediscovering

- **CSV has no SoftEther port.** Only the HTML host table does. Read it from the cell anchored on
  `howto_softether.aspx` (`TCP: 443`, optionally `UDP: Supported`), **not** from the row's OpenVPN
  `tcp=` parameter — those are different ports.
- CSV quirks: first line `*vpn_servers`, header prefixed `#`, end line `*`, `Ping` may be `-`,
  `Speed` is **bits/s**, `Uptime` is seconds, operator/message may contain commas (quoted).
- Mirror fallback for the CSV: `https://cdn.jsdelivr.net/gh/GeorgeXie2333/vpngate-list-mirror@latest/data/vpngate.csv`.
  There is **no** mirror for the HTML port table.
- The SoftEther plugin's own SOAP endpoint is dead; don't chase it.
- `vpncmd` invocation is `vpncmd.exe /CLIENT localhost /CMD <command> <args>`.
- **`vpncmd` hangs if its stdout is a real console** (running it from Git Bash blocked for 2 minutes).
  Always spawn it through `Vpncmd` (piped stdout) — that is also why `doctor` works.
- `NicList` / `AccountList` / `AccountStatusGet` print `label|value` **one pair per line**, labels
  localized. Match values, never labels (`_value_cells`).
- `AccountStatusGet` on a disconnected account returns **rc=37**; `AccountDisconnect` on a
  disconnected account also returns non-zero. Both are normal for an idempotent stop.
- **Never parse vpncmd status text.** Connection truth = adapter IPv4 + default route on the adapter +
  egress changed.
- Adapter while DHCP is pending shows a **169.254 link-local** address; `adapter_ipv4` filters those,
  which is why the first M1 read looked "up" but was not.
- `egress_ip` defaults to **IPv4** (`family="ipv6"` is only the leak probe). When IPv4 breaks (see
  the disconnect bug) a public-IP endpoint happily answers over IPv6, which previously looked like
  success.
- The installer creates the virtual NIC itself. `NicCreate` stays in the driver as an idempotent fallback.
- `.vpngate/m0-install.ps1` is the elevated install helper; keep it for reinstall/repair.

## Phase 1 is complete

M0-M7 are done and verified on this machine. Done means: one command picks the best node, verifies
it from the OS, survives a node dying, reports leaks, and `disconnect` restores routing and DNS.

**Remaining, in priority order:**

1. **Run `leak --block-ipv6` once from an elevated shell** and confirm both directions (off, and
   `disconnect` puts IPv6 back). The code path is written but could not be executed unelevated here.
2. **M8 / Phase 2 — the desktop UI** — **DONE 2026-11-28**, and the tray icon,
   auto-start at login and the installer landed in M9 (see below).
3. **Kill switch** (still on the roadmap, not in v1): IPv6 proves traffic can leave outside the
   tunnel, so this is the honest next security feature, not a nicety.

## Phase 2 (desktop UI) — done 2026-11-28

`py -3 -m vpngate ui` (or `python -m vpngate.gui`) opens the Tkinter window. Four tabs: **Status**
(the `status` facts + live traffic + graph + log tail), **Servers** (feed table, country filter,
"Ping all nodes", connect selected), **Settings** (every `config.py` key, saved to
`.vpngate/config.json`), **Diagnostics** (`doctor`, leak check, block/unblock IPv6). Connect runs
one-shot or with **Stay connected**, which is the existing `session.Supervisor`.

Rules that keep it cheap to maintain:

- Workers (feed, probe, connect, watch, doctor, leak, status poll, traffic sample) only put events on
  a `queue.Queue`; the Tk thread drains it (`App._drain`, every 120 ms). No widget is touched from a
  thread, so a 45 s connect cannot freeze the window.
- Status comes from `__main__._status_snapshot`, so the window and `vpngate status --json` cannot
  drift apart. Connect is `SoftEtherDriver.start()` under `InstanceLock`.
- `Supervisor.stop_requested` (new `request_stop()`) is how Disconnect stops a watch without killing
  the process; Ctrl+C still lands on the same "interrupted" path, and the tunnel is left up.
- Traffic: `traffic.read_counters(alias)` reads `iphlpapi!GetIfTable` through ctypes (860-byte
  `MIB_IFROW`) once a second — no process per sample. `RateMeter` turns two samples into bit rates,
  session totals and a 60-point series for the graph.

**Live-verified 2026-11-28** with a driver script that built the real `App`, selected each tab and
called the real handlers, plus a real session:

```
layout      1140x780, all four tabs laid out, table 542 px, graph 236 px, settings 647 px
latency     3/3 JP nodes probed in 0.6 s (only 3 of 42 JP nodes publish a SoftEther port today)
connect     126.36.20.200:1305 -> adapter 10.211.1.39, egress 126.36.20.200, latency 204 ms
traffic     adapter VPN, 2.7 kbit/s down / 16.6 kbit/s up, 3.2 KB in / 2.3 KB out
log tail    12 lines, warnings coloured
disconnect  session cleared, egress back to 106.215.179.157, route back on 'Wi-Fi'
watch       sweep -> watching 126.36.20.200; Disconnect -> 'interrupted by the user', tunnel down
failure     TEST-NET node -> error dialog, node blacklisted, nothing left connected
settings    wrote/read watchdog_interval, preferred_countries, min_speed_mbps, block_ipv6;
            a non-numeric value is rejected with a dialog and nothing is written
```

Measured while building it (don't rediscover):

- `GetIfTable` names an interface `\DEVICE\TCPIP\{GUID}`; the friendly alias only comes from
  `Get-NetAdapter`, whose `InterfaceIndex` equals `MIB_IFROW.dwIndex`. Cache that map (5 min), or the
  sampler spawns PowerShell every second.
- Substring alias matching is wrong here: `"VPN"` sits inside `"OpenVPN Connect DCO Adapter"`.
  `traffic.best_alias` ranks equality, then prefix, then reverse prefix, then substring.
- `MIB_IFROW.dwOperStatus` uses `INTERNAL_IF_OPER_STATUS`: **5 = connected**, 0 = down (Windows 11).
- A relay's SoftEther port cannot be probed *through* the tunnel it provides (its own address routes
  through the tunnel), so the Status latency fact shows the last physical-path probe instead.
- `Supervisor.run()` prints; the GUI wraps it in `contextlib.redirect_stdout(_NullWriter())` so a
  window launched without a console does not spew status lines. Side effect: other prints in the
  process are muted while a watch run is in progress.
- Tk does not lay out an unselected notebook tab (`winfo_height()` returns 1), so layout checks must
  `select()` the tab first. This is also why `window mapped` matters for a first paint.

## IPv6 containment — fixed 2026-11-28 (the "VPN does nothing" bug)

Reported symptom: after `connect`, a "what is my IP" page in the browser showed the **same
address as before**. Reproduced and measured:

```
IPv4  tunneled    curl -4 https://api.ipify.org -> 219.100.37.246  (router exit, not ISP)
IPv6  leaking     curl -6 https://api6.ipify.org -> 2401:4900:8fcb:...  (Wi-Fi's real address)
default route     VPN - VPN Client (metric 2)   <- IPv4 was always correct
```

Cause: SoftEther 4.44 carries **no IPv6**. Chrome/Edge use Happy Eyeballs and try IPv6 first, so
IP-check pages answered over IPv6 and displayed the ISP address. This is the M6 leak seen from
the user's side; nothing was wrong with the tunnel itself. `block_ipv6` existed but defaulted to
**False**, so a plain `connect` never contained it.

Fix — `vpngate/guard.py`, one Windows Firewall outbound rule (`vpngate-ipv6-block`,
`remoteip=::/1,8000::/1` so loopback is untouched):

- one rule covers **every application**, not just the browser;
- it is instant and removed with one command — no adapter state is left behind;
- deliberately **not** `Disable-NetAdapterBinding ms_tcpip6`: that restarts the physical NIC and
  would drop the tunnel that NIC carries.
- needs Administrator → `guard._elevated_netsh` runs netsh through
  `Start-Process -Verb RunAs -Wait -PassThru`, so an unelevated `connect` shows **one UAC prompt**.
  Declined (`exit 9009`) leaves the tunnel up and the leak reported, never hidden.
- `block_ipv6` now defaults to **True**; `connect --no-block-ipv6` opts out.
- `disconnect` calls `guard.release()` first (idempotent), then the old
  `session.json: ipv6_blocked` binding restore for sessions created before this change.
- `status` shows `ipv6 tunnel contained | NOT contained`, and while disconnected it reports a
  stale rule left by a crash with "run `vpngate disconnect`".
- GUI: Connect applies it, Disconnect reverts it, Diagnostics Block/Unblock now drive the rule.

Verified live on this machine (elevated script, then the real CLI path):

```
contain        rule added, ipv6 egress None, leak check ok=True (ipv6_leak=False, dns_leak=False)
release        rule removed, ipv6 egress 2401:4900:8fcb:... again
connect (CLI)  UAC path from an unelevated shell worked; IPv4 123.48.124.169, curl -6 empty
leak           [ OK ] no leaks
disconnect     "IPv6 restored (firewall rule removed)"; IPv6 + IPv4 back to the ISP
```

**Still open:** DNS-over-HTTPS inside the browser bypasses the system resolver (the rule does not
cover it), and the browser may keep a cached page/connection — the honest remaining gap is DoH,
not the tunnel. A real kill switch (block all non-tunnel egress) is still roadmap.

## UI redesign — 2026-11-28

`vpngate/gui.py` was rebuilt as a proper app shell instead of a tab strip. **Only the
presentation half changed** (theme, layout, four page builders, `_set_badge`,
`_on_traffic`, `_draw_graph`); every worker, queue handler and state call below the
layout is the same code the CLI drives.

```
shell
  rail   212 px, fixed: brand mark, Overview/Servers/Settings/Diagnostics, version + admin line
  main   state pill + page title + endpoint subtitle + Connect/Disconnect/Stay connected
         content (pages stacked in one grid cell, tkraise)
         status bar
```

Design rules that keep it coherent - follow them when adding widgets:

- **One palette**: `BG` window, `SIDEBAR` rail, `SURFACE` cards, `SURFACE_HI` inputs/hover,
  `BORDER`/`BORDER_SOFT` outlines and separators, `ACCENT` for the single primary action,
  `GREEN`/`YELLOW`/`RED` strictly for state. No third accent colour.
- **One card component**: `self._card(parent, title, meta=, action=, pad=)` returns
  `(card, body)`; header is always 16 px inset, body padding is the `pad` argument (use
  `pad=0` for the table and the two text wells so they sit flush).
- **One button factory**: `self._button(parent, text, command, kind)` with
  `primary | ghost | quiet`, hover handled by bindings. `ttk.Button` is gone from the
  chrome (it could not do flat hover), so `_update_buttons` now drives `tk.Button`.
- **Type**: `_font(size, weight, family)`; sizes are 20 (traffic), 15 (page title),
  9 body, 8 labels/help; `FONT_MONO` (`Consolas`) for addresses, log and report only.
- Overview facts are a two-column key/value list with hairline separators that stretches
  to the card height (no dead space, verified no label overflows at 1180x800).
- Traffic numbers are split value/unit (`split_rate`) so the unit can be small; the graph
  draws a filled download area, both smoothed lines, end dots, a peak label and
  "last 60 s".
- The node table is striped with `even`/`odd` tags **first** and the colour tag second, so
  the stripe sets the background and the latency colour still wins the foreground.

Layout verification (no screenshots - Tk cannot be captured by the browser tools):
`.vpngate/design/check_ui.py` builds the real `App` on an alpha-0 root, walks every page,
checks widget sizes, injects a traffic sample, renders three table rows and reports
overflow. Run `py -3 .vpngate/design/check_ui.py` after touching the layout.

```
window 1180x800  rail 212  pages 920x662  table 896x457 (rowheight 27)
overview cards 398x350 / 502x350 / 920x298   log text 896x248   facts overflow: none
settings scrollregion 899x2043 (24 widgets)  diagnostics report 896x513
traffic 2.7 Mbit/s + 186.0 kbit/s split into value/unit, graph 468x168, 11 items
```

**Not visually reviewed** by a human or a screenshot: the numbers above prove geometry,
not taste. Open it with `py -3 -m vpngate ui`.

## M9 — Windows desktop client — done 2026-11-30

`py -3 -m vpngate ui` opens the real app now (`vpngate/desktop.py`);
`ui --classic` keeps the M8 Tk window. Shippable outputs:
`dist/VPnGate/VPnGate.exe` (app folder), `dist/VPnGate/Uninstall VPnGate.exe`
and `dist/VPnGate-Setup-1.0.0.exe`.

```
py -3 -m vpngate ui            # window + tray, from source
py -3 -m vpngate desktop --selftest    # open, wait for the page, exercise the API, exit
.vpngate/build-venv/Scripts/python.exe packaging/build_exe.py   # build both outputs
dist\VPnGate-Setup-1.0.0.exe --dry-run   # print the install plan and detected state
```

### Shape

```
desktop.py   entry, single instance, loopback HTTP server (token), WebView2 window,
             tray wiring, notifications, autostart, --uninstall
api.py       Hub: connect (watch or one-shot), disconnect, status, traffic, feed,
             ping, doctor, leak, settings, autostart  <- the only thing the UI calls
tray.py      ctypes Shell_NotifyIcon: icon, native popup menu, NIF_INFO toasts
setup.py     install/uninstall: files, shortcuts, HKCU Run, uninstall entry, firewall;
             inspect_install/verify_install feed the wizard's repair path
web/         index.html + app.css + app.js + logo.svg (no build step, no CDN)
```

### Why these choices (don't relitigate without measuring)

- **WebView2 through pywebview**, not Tk: the user asked for a professional, native
  Windows feel. The window is a real Win32 frame (native caption, snap, high DPI) with
  a Chromium view; the title bar is turned dark with `DwmSetWindowAttribute`
  (20, fallback 19; then 35/36/34 for caption/text/border) and the icon comes from
  `LoadImageW` + `WM_SETICON`. `window.native.Handle` is the HWND.
- **The tray menu is a real Win32 menu** (`CreatePopupMenu` + `TrackPopupMenu` with
  `TPM_RETURNCMD`), not pystray: it inherits the Windows theme, keyboard navigation,
  checkmarks and the bold default item, and it costs no dependency. The menu is
  rebuilt on every right-click from `Desktop._menu`, so it always matches live state -
  therefore the provider must not do I/O (countries come from `hub.known_countries()`,
  which reads the in-memory feed only).
- **Notifications are `NIF_INFO` balloons**, which Windows 10/11 turn into Action Center
  toasts. The icon swaps between `icon.ico` and `icon-active.ico` (green) on state.
- **The UI talks to Python over loopback HTTP**, not a JS bridge: the page is a normal
  web app, a browser can open it (`--web-only`) when WebView2 is missing, and every
  request carries `X-VPNGate-Token`; `/api/*` also checks the `Host` header, and the
  HTML is served with a strict CSP. Nothing leaves 127.0.0.1.
- **Requests never block on the tunnel.** connect/disconnect run on worker threads;
  `status` is polled by a background thread every 5 s (an egress HTTPS call plus two
  PowerShell spawns is ~1-2 s) and readers get the last snapshot; traffic is sampled
  every 1 s from `iphlpapi` through `traffic.RateMeter`.
- **The API reuses `__main__._attempt / _record_session / _session_baseline / _target`**
  so the app, the tray and `vpngate connect` cannot drift apart.

### Gotchas found the hard way

- `window.events.closing` handler: **return `False` to cancel the close** (`Event.set`
  returns True when a handler returned False, and the platform sets `args.Cancel` from
  that). Returning `True` while quitting lets the window go. `hide/show/destroy` all
  marshal through `Invoke`, so the tray thread may call them.
- A windowed exe has `sys.stdout is None`; `desktop._prepare_streams()` points both
  streams at `%LOCALAPPDATA%\VPnGate\logs\app.log` so `print()` in `session.py`/`api.py`
  cannot raise.
- Frozen builds must not keep state beside the exe: Program Files is read-only.
  `desktop._prepare_state_dir()` sets `VPNGATE_HOME=%LOCALAPPDATA%\VPnGate`.
- `secrets.compare_digest` for the token; `ThreadingHTTPServer` with `HTTP/1.1` needs an
  exact `Content-Length` on every response (the helpers do it).
- **Disconnect was refused while the connect worker was still finishing** (`busy()`),
  so pressing Disconnect right after "Connected" did nothing. It now stops the
  supervisor, joins the worker, then tears down (2.9 s measured). Regression: build a
  `vpngate.api.Hub` with `settings.block_ipv6 = False` (in memory, so no UAC), connect,
  poll `snapshot()["status"]["verified"]`, then call `disconnect(wait=True)` at once and
  assert the state is disconnected and the egress is back to the baseline.
- `winreg.DeleteKeyEx(key, sub_key, access=..., reserved=...)`: `access` is the **third**
  argument. Passing the WOW64 flag positionally silently leaves the Apps & features
  entry behind.
- Uninstall runs from the exe it is deleting: a detached `.cmd` retries `rmdir /s /q`
  for a minute (`timeout` needs a console a detached process does not have, so `ping`
  provides the delay). The folder is gone ~4 s after `--uninstall --yes`.
- The setup exe is one-file with the app folder as data; `%TEMP%\_MEIxxxx\payload` is
  the source. `--dry-run` prints it, which is how build problems are diagnosed.
- Icons are generated, not drawn by hand: `packaging/make_icon.py` rasterises a shield
  badge (rounded square + shield + keyhole) at 9 sizes into DIB entries - stdlib only,
  no Pillow. Rerun it if the art changes; both exes and the tray use those files.

### Verified on this machine (2026-11-30)

```
source selftest      page_ready=True, state ok, css 20 KB, feed 77 nodes, tray up, exit 0
frozen selftest      dist/VPnGate/VPnGate.exe and the installed copy: same, exit 0
ui (browser)         overview/relays/settings/diagnostics at 1240x820 and at 660 px:
                     rail, hero + dial, 4 stats, graph, details, 68-77 relays, 4 settings
                     groups, doctor/leak/log; no console errors, /api/state always 200
live connect         probe -> rank TH 184.82.91.229 94 ms -> adapter 10.211.1.26,
                     egress changed from 106.215.179.157, 94 kbit/s down / 91 kbit/s up
                     on interface 'VPN'
live disconnect      immediate disconnect after connect: 2.9 s, egress back to
                     106.215.179.157, route back on 'Wi-Fi', events connected+disconnected
installer            --dry-run; --user --silent created files, Start menu + desktop
                     shortcuts, HKCU uninstall entry and the Run value; the installed exe
                     passed --selftest; --uninstall --yes removed shortcuts, entry, Run
                     value and the folder (checked individually)
```

Not verified: the setup wizard's appearance (Tk, only smoke-tested that it starts),
 a machine-wide install with the real UAC prompt, and the toasts/tray menu observed by
eye - the menu was built and dispatched programmatically, the balloons were sent.

## 1.0.1 — the window that would not scroll — fixed 2026-12-01

Reported from real use: no page had a scrollbar, and the bottom of Overview, Relays,
Settings and Diagnostics could only be reached by dragging the window taller.

Measured in Chromium at 1180x620 instead of guessed: `.app` was 620 px (100vh) while
`main` reported **2197 px**, and `.content` — its flex child, `flex: 1` plus
`overflow-y: auto` — had `clientHeight == scrollHeight`, so there was nothing to scroll
and `body { overflow: hidden }` clipped the rest. Even the unfilled Overview page is
~709 px at that width, taller than the 532 px content area, which is why everyone saw it.

Cause: a grid row and a flex item both default to `min-height: auto`, i.e. their
**content** height. The 100vh shell was therefore never a constraint on `main`, and the
scroll container never became smaller than its content.

Fix, in `vpngate/web/app.css` only:

- `.app` gets `grid-template-rows: minmax(0, 1fr)` so the single row is the window, not the content.
- `main` gets `min-height: 0` and `overflow: hidden` — the load-bearing line, with a comment saying so.
- `.content` gets `min-height: 0`, `overflow-x: hidden` and `scrollbar-gutter: stable`.
- `.rail` gets `min-height: 0` + `overflow-y: auto`, so the nav and version chip stay reachable on a short window.

Verified: at 620 px tall, `main` == 620 and the content area is 532 px; each of the four
pages scrolls to its end (`scrollTop` moved to the maximum) with a filler making them long.
Not verified: inside `VPnGate.exe`'s own WebView2 window at real DPI, and the built 1.0.1
installer — this was a browser check with the window's CSS, not a run of the exe.

Version is now `1.0.1` in `vpngate/__init__.py`, `packaging/installer.py` and the HTML
fallback chip; `docs/releases/v1.0.1.md` carries the notes the workflow publishes.

## Gotchas for the next agent

- Do not add third-party dependencies. Stdlib only, by decision (§13.2).
- GPL-3 reference repos (`davegallant/vpngate`, `AshSmbatyan/...`) are **ideas only** — never copy code.
- `.vpngate/` and `reference/*` (except `reference/README.md`) are gitignored; don't commit caches.
- Keep `select.py` free of I/O and `softether.py` free of country logic.
- `list --sort latency` uses the feed's historical ping on purpose; only `test` measures.
- `connect --server N` numbers come from `select.sort_by(servers, "score")` (no probing), which is the
  same table `connect` prints when `--server` is omitted — not the `test` latency table.
- Windows console: `__main__` reconfigures stdout to UTF-8 with `errors="replace"` **and
  `line_buffering=True`** (a redirected `--watch` log must stay readable live); keep CLI output ASCII.
- `status` calls `InstanceLock.holder()`, which **deletes a stale lock** whose PID is gone. PID
  liveness uses `OpenProcess` + `GetExitCodeProcess`; never `os.kill(pid, 0)` on Windows (it
  terminates the process).
- `leak` writes its own DNS queries with `struct`/`socket`: no dnspython, and no dependence on
  `nslookup` text. A resolver that *answers* is not a resolver that is *used* — the verdict follows
  the lowest-metric adapter's DNS order.
- IPv6 egress (`api6.ipify.org`) is the only trustworthy IPv6 test: a Wi-Fi adapter keeps a global
  address during a session, so "has an address" says nothing.
- `connect --watch` needs the process to stay alive; it holds `.vpngate/lock.json` while it does.
- Never let a test session end without confirming `curl -4 https://api.ipify.org` returns the ISP IP.
- `connect` with no `--server` now means **auto-select**; `--server` is the manual path. The numbers
  in an interactive table are the *probed/ranked* list, while `--server N` numbers come from
  `sort_by(score)` — they are different tables, by design.
- `VPnGate.exe` (repo root) is a PyInstaller one-file build of `packaging/vpngate_gui.py`,
  windowed and stdlib-only; rebuild with `packaging/build_exe.py` (instructions in its docstring,
  venv + PyInstaller live under `.vpngate/`). The exe sets `VPNGATE_HOME` to `<exe dir>/.vpngate`
  because a one-file bundle unpacks to a temp dir that is deleted on exit: keep the exe in the repo
  root or it starts from an empty state. Launching the exe must not change CLI behaviour.
- Servers table sorting: a heading click sets `_sort_column` and toggles `_sort_desc`; `_sorted()`
  then sorts by that column and pins rows with no measurement last, in both directions. Choosing the
  Sort dropdown clears `_sort_column` (`on_sort_change`), so keep all ordering in `_sorted()` or the
  rows will disagree with the arrows.
