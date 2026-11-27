# reference/ — prior art, docs, samples, installers

Everything here is **read-only reference material**. Nothing in this folder is imported by
`vpngate/` at runtime; it exists so we can look at how somebody else already solved a piece
of this problem instead of guessing.

Fetched 2026-11-27. Cloned with `--depth 1` (no history). Commits are recorded below.

> **License discipline:** two of these are **GPL-3**. Read them for *ideas and behaviour*,
> do not copy code into our MIT-ish project. MIT ones may be adapted with attribution.

---

## repos/

### MIT — safe to adapt with attribution

| Repo | Commit | What it is | What we take |
|---|---|---|---|
| `sjakthol/vpngate-client` | `214f072` | The original Python VPNGate CLI (2015). Single file, py3. | The skeleton of "parse feed → probe endpoints → connect → offer next". Our `select.py`/`probe.py` descend from this shape. |
| `sinspired/VpngateClient` | `cc56bad` | A maintained fork of the above. Adds latency sort, Windows colour output, and a **"stable for 5 min → save to qualified list"** idea. | The qualified/keep-list concept (our blacklist's inverse) and Windows-specific connect handling. |
| `dzianisv/vpngate-client` | `962f910` | Another fork; adds systemd units and **netns-based leak proofing**. | The leak-proofing mindset. Not directly portable to Windows, but it shows what "no leaks possible" actually requires. |
| `hoang-rio/vpn-gate-openvpn-udp` | `f9ba846` | **The most useful repo here for our architecture.** Scrapes the HTML host table because the CSV lacks ports, and extracts the **SoftEther TCP port** (`TCP: 443`), L2TP/SSTP flags, and per-server OpenVPN TCP/UDP ports. | `vpngate/feed.py` port discovery: how to map the HTML table row → IP → SoftEther port. Also its config cache keyed by `ip_proto_port`. |
| `hook-s3c/vpngate-automator` | `d043521` | Small automation: fetch list, pick, connect, keep alive, touch the firewall. | The keep-alive/firewall handling and the "automate the boring loop" framing. |
| `GeorgeXie2333/vpngate-list-mirror` | `29eb5a3` | Not a client — a **hardened mirror** of the feed, republished as JSON every 6h with SHA-256 manifests, plus a Cloudflare Worker TCP prober. 5264 JSON files (~102 MB). | 1) `mirror/validate.py` → the definitive handling of dirty CSV fields (notably `Ping == "-"`), canonical base64 + config validation. 2) The fallback feed idea: if `vpngate.net` is unreachable, read this mirror's `pool/servers.json`. |

### GPL-3 — ideas only, no code

| Repo | Commit | What it is | What we take |
|---|---|---|---|
| `davegallant/vpngate` | `27f01f0` | The closest PC prior art: a polished Go CLI (`list`/`connect -d`/`status`/`logs -f`/`disconnect`, `--sort ping`, `--min-score`, JSON output, cached list, daemon + supervisor split). | **The CLI surface and the supervisor/daemon split.** Our command set and flags are deliberately close to this, since it is the shape people already expect. Behaviour, not bytes. |
| `AshSmbatyan/vpngate-ovpn-parser` | `f6c01cc` | Tiny script that turns the feed into one `.ovpn` per server. | Nothing beyond a sanity check on config extraction. |

### No license file — read-only, do not copy

| Repo | Commit | What it is | What we take |
|---|---|---|---|
| `kurojs/ovpngate` | `e15ae18` | The nicest UX of the bunch: Go TUI, favourites, country cycling, **UAC elevation only at connect time**, connection timeout with diagnostics, config sanitisation. | Ideas for the later UI: unprivileged browsing, elevated connect; and its "cancel in-flight connection" key handling. |
| `lcabral37/ai-vpngate-gui` | `37e0107` | Single-file Tkinter GUI + pystray tray with auto-reconnect. | Reference for the Phase-2 tray approach (not the code). |
| `ChamodGamhewa/VPN-Gate-Client-GUI` | `707d25f` | README/screenshots only — no source. | Nothing. Kept for completeness of the survey. |

---

## docs/

| File | Source | Why |
|---|---|---|
| `softether-vpncmd-client-reference.txt` | softether.org manual §6.5 (HTML + extracted text) | **The command reference we code against**: `AccountCreate`, `AccountSet`, `AccountPasswordSet`, `AccountRetrySet`, `AccountConnect`, `AccountStatusGet`, `NicCreate`, `AccountExport`… |

Key syntax confirmed from it:

```
NicCreate    <nicname>
AccountCreate <name> /SERVER:host:port /HUB:hubname /USERNAME:user /NICNAME:nicname
AccountSet    <name> /SERVER:host:port /HUB:hubname          # retarget an existing account
AccountPasswordSet <name> /PASSWORD:pass /TYPE:standard
AccountAnonymousSet <name>
AccountRetrySet <name> /NUM:0 /INTERVAL:5
AccountConnect <name>   |  AccountDisconnect <name>
AccountStatusGet <name> |  AccountList | AccountGet <name>
AccountStatusHide <name>    # suppress the GUI popup on connect
```

## samples/

| File | What |
|---|---|
| `vpngate-iphone-feed.csv` | Live `https://www.vpngate.net/api/iphone/` snapshot (99 lines, ~1.29 MB) — the exact dirty shape our parser must survive. |
| `vpngate-hosts-page.html` | Snapshot of `https://www.vpngate.net/en/` — the **HTML host table**, the only place the SoftEther TCP port (`TCP: 443`) and per-server OpenVPN TCP/UDP ports live. 97 `do_openvpn.aspx` rows. |

## installers/

| File | What |
|---|---|
| `vpngate-client.zip` | Official **SoftEther VPN Client + VPN Gate Client Plugin**, `vpngate-client-2026.11.27-build-9807.166273.zip`, from `download.vpngate.jp`. This is the runtime our `vpncmd` driver talks to. Apache-2.0 (see `vpngate-client/License.txt`). |
| `vpngate-client/vpngate-client-v4.44-9807-rtm-2025.04.16.exe` | Extracted **SoftEther VPN Client 4.44 build 9807** installer (56 MB). This is the M0 install step. |
| `vpngate-client/xmlrpc.config` | The plugin's own list source: `http://list-server-tmp-2.vpngate.net/vpngate.asmx?op=GetVpnGateHostList` — a SOAP endpoint the plugin polls instead of scraping the website. **Dead as of 2026-11-27**: every call 302s to a SoftEther notice page, so the HTML table stays our only source of SoftEther ports. |
| `vpngate-client/VPNGate.dat`, `VPNGate.db` | The plugin's cached server list in its own format (opaque; useful only if the SOAP endpoint turns out to be blocked). |
