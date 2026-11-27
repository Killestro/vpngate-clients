# vpngate-autoconnect

A Windows PC app that auto-connects to the fastest working **VPNGate** free relay — pick a country or let it choose, connect, stay connected, and fail over to another server when the current one dies.

**Status:** planning. No application code yet.

- **Tunnel engine:** SoftEther VPN Client, driven by `vpncmd`
- **Supervisor:** Python 3.14, standard library only (no pip, no venv)
- **Phase 1:** headless CLI (manual + latency/region auto-selection)
- **Later:** PC tray UI, then an Android app

> ⚠️ VPNGate relays are run by volunteers. Traffic is visible to whoever operates the node. Don't use this for banking, logins, or anything you wouldn't route through a stranger's server.

## Docs

| Path | What |
|---|---|
| [`docs/PLAN.md`](docs/PLAN.md) | The full build plan: verified facts, architecture, connect lifecycle, CLI surface, milestones M0–M8, risks, mobile strategy, prior-art index |
| [`reference/README.md`](reference/README.md) | Index of the downloaded prior art (12 repos, with licenses and what each is used for), the SoftEther command reference, and feed samples |

## Repo layout

```
docs/PLAN.md          the plan (the artifact of record)
reference/            third-party reference material — gitignored except its README
  README.md             index: repo, license, what we take from it
  docs/                 SoftEther vpncmd §6.5 command reference (html + txt)
  samples/              live VPNGate CSV feed + live HTML host table
  installers/           SoftEther VPN Client 4.44 build 9807 + VPNGate plugin
vpngate/              the application (M2 onward)
```

## Before anything runs

The SoftEther VPN Client on this machine is a broken leftover: no `sevpnclient` service, a ghost "VPN - VPN Client" adapter, and a `vpncmd` stub in `System32` that refuses to run. **M0** in the plan is the clean reinstall:

```
reference\installers\vpngate-client\vpngate-client-v4.44-9807-rtm-2025.04.16.exe
```

Then confirm the client's own `vpncmd` answers `NicList` / `AccountList`.
