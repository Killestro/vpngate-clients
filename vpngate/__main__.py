"""CLI: `py -3 -m vpngate <command>`.

Phase 1: doctor, list, test, servers, connect (manual, auto-select, --watch),
status, disconnect, leak (DNS + IPv6).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
import time

from . import __version__, config, feed, guard, leaks, netutil, probe, select, session, state, ui
from .softether import SoftEtherDriver, TunnelError, Verification, doctor
from .state import Blacklist, Log, Store
from .vpncmd import VpncmdError

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_UNAVAILABLE = 3


def _console_setup() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            # Line buffering keeps `connect --watch > file` readable live; a
            # block-buffered redirect hid every message until the process died.
            stream.reconfigure(  # type: ignore[union-attr]
                encoding="utf-8", errors="replace", line_buffering=True
            )
        except (AttributeError, OSError):
            pass


def _mbps(bps: int) -> str:
    return f"{bps / 1_000_000:.0f} Mbps"


def _age(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"


def _table(headers: list[str], rows: list[list[str]], *, right: set[int] | None = None) -> str:
    right = right or set()
    widths = [len(h) for h in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    def line(cells: list[str]) -> str:
        parts = []
        for index, cell in enumerate(cells):
            parts.append(cell.rjust(widths[index]) if index in right else cell.ljust(widths[index]))
        return "  ".join(parts).rstrip()
    out = [line(headers), line(["-" * w for w in widths])]
    out.extend(line(row) for row in rows)
    return "\n".join(out)


def _warn(discovery: feed.Discovery) -> None:
    for warning in discovery.warnings:
        print(ui.warn(warning))


def _candidates(args, settings, store, log, *, force: bool | None = None):
    discovery = feed.discover(
        settings,
        force=getattr(args, "refresh", False) if force is None else force,
        store=store,
        log=log,
    )
    countries = list(getattr(args, "country", None) or settings.preferred_countries)
    if getattr(args, "fastest", False) and not getattr(args, "country", None):
        countries = []  # --fastest means "no region preference", even with preferred countries set
    servers = select.filter_servers(
        discovery.servers,
        countries=countries,
        exclude=settings.exclude_countries,
        min_speed_mbps=settings.min_speed_mbps,
        max_sessions=settings.max_sessions,
        blacklist=Blacklist(store, settings.blacklist_ttl),
    )
    return discovery, countries, servers


def cmd_list(args) -> int:
    settings = config.load()
    store, log = Store(), Log()
    discovery, countries, servers = _candidates(args, settings, store, log)
    servers = select.sort_by(servers, args.sort)
    total = len(servers)
    if args.limit:
        servers = servers[: args.limit]

    if args.json:
        print(json.dumps(
            {
                "source": discovery.source,
                "fetched_at": discovery.fetched_at,
                "age_seconds": round(discovery.age, 1),
                "countries": discovery.countries(),
                "warnings": discovery.warnings,
                "total_matching": total,
                "servers": [
                    {**server.to_dict(), "endpoint": server.endpoint, "speed_mbps": round(server.speed_mbps, 2)}
                    for server in servers
                ],
            },
            indent=2,
        ))
        return EXIT_OK

    scope = ", ".join(countries) if countries else "any country"
    print(
        f"{total} node(s) matching {scope}  |  feed {_age(discovery.age)} old ({discovery.source}), "
        f"{len(discovery.servers)} total"
    )
    _warn(discovery)
    if not servers:
        print("Nothing to show. Try --country JP, lower min_speed_mbps in .vpngate/config.json, or --refresh.")
        return EXIT_OK

    rows = []
    for index, server in enumerate(servers, 1):
        rows.append([
            str(index),
            server.endpoint,
            server.country_short,
            "-" if server.ping is None else f"{server.ping} ms",
            _mbps(server.speed_bps),
            str(server.sessions),
            f"{server.score:,}",
        ])
    print(_table(
        ["#", "endpoint", "cc", "ping", "speed", "sessions", "score"],
        rows,
        right={0, 3, 4, 5, 6},
    ))
    print("\nping is VPNGate's historical average; `vpngate test` measures from this machine.")
    return EXIT_OK


def cmd_test(args) -> int:
    settings = config.load()
    store, log = Store(), Log()
    discovery, countries, servers = _candidates(args, settings, store, log)

    pool = select.sort_by(servers, "score")[: args.top]
    if args.json and not pool:
        print(json.dumps({"countries": countries, "servers": []}, indent=2))
        return EXIT_OK

    if not args.json:
        scope = ", ".join(countries) if countries else "any country"
        print(f"probing {len(pool)} of {len(servers)} node(s), {scope}  |  feed {_age(discovery.age)} old")
        _warn(discovery)
        if not pool:
            print("No candidates to probe.")
            return EXIT_OK
        sys.stdout.write(f"probing {len(pool)} nodes with {settings.probe_workers} workers ...")
        sys.stdout.flush()

    reachable = probe.probe_settings(pool, settings)
    reachable = select.rank(reachable)

    if args.json:
        print(json.dumps(
            {
                "countries": countries,
                "probed": len(pool),
                "reachable": len(reachable),
                "servers": [
                    {**server.to_dict(), "endpoint": server.endpoint}
                    for server in reachable
                ],
            },
            indent=2,
        ))
        return EXIT_OK if reachable else EXIT_FAIL

    print(f" {len(reachable)}/{len(pool)} reachable\n")
    if not reachable:
        print("No node answered on its SoftEther port. The network may block these, or try another country.")
        return EXIT_FAIL

    rows = []
    for index, server in enumerate(reachable, 1):
        rows.append([
            str(index),
            server.endpoint,
            server.country_short,
            f"{server.latency_ms:.0f} ms",
            _mbps(server.speed_bps),
            str(server.sessions),
            f"{server.score:,}",
        ])
    print(_table(
        ["#", "endpoint", "cc", "latency", "speed", "sessions", "score"],
        rows,
        right={0, 3, 4, 5, 6},
    ))
    print("\nlatency = min of 3 TCP handshakes to the SoftEther port (the port we will use).")
    return EXIT_OK


def cmd_servers(args) -> int:
    settings = config.load()
    store, log = Store(), Log()
    discovery = feed.discover(settings, force=args.refresh, store=store, log=log)
    with_port = sum(1 for server in discovery.servers if server.port_known)

    if args.json:
        print(json.dumps({
            "source": discovery.source,
            "age_seconds": round(discovery.age, 1),
            "total": len(discovery.servers),
            "with_softether_port": with_port,
            "countries": discovery.countries(),
            "warnings": discovery.warnings,
        }, indent=2))
        return EXIT_OK

    print(f"feed: {discovery.source}, fetched {_age(discovery.age)} ago")
    print(f"nodes: {len(discovery.servers)}  |  with SoftEther port: {with_port}")
    print(f"cache: {store.root / feed.CACHE_FILE}")
    _warn(discovery)
    rows = [[short, long_, str(count)] for short, long_, count in select.country_summary(discovery.servers)]
    print()
    print(_table(["cc", "country", "nodes"], rows, right={2}))
    return EXIT_OK


def cmd_doctor(args) -> int:
    settings = config.load()
    checks = doctor(settings)
    if args.json:
        print(json.dumps([
            {"name": c.name, "ok": c.ok, "fatal": c.fatal, "detail": c.detail} for c in checks
        ], indent=2))
    else:
        print(ui.banner(
            f"vpngate doctor  v{__version__}",
            f"python {sys.version.split()[0]}  |  "
            f"admin: {'yes' if netutil.is_admin() else 'no'}",
        ))
        print()
        for check in checks:
            if check.ok:
                mark = ui.paint("[ OK ]", "green")
            elif check.fatal:
                mark = ui.paint("[FAIL]", "bright_red")
            else:
                mark = ui.paint("[WARN]", "yellow")
            print(f"{mark} {ui.paint(check.name, 'bold')}  {ui.hint(check.detail)}")
        failed = [c for c in checks if c.fatal and not c.ok]
        print()
        if failed:
            print(ui.fail(
                f"{len(failed)} blocking check(s) failed; fix those before connect."
            ))
        else:
            print(ui.ok(
                "preflight clean - connect with: py -3 -m vpngate connect --country JP"
            ))
    failed = [c for c in checks if c.fatal and not c.ok]
    return EXIT_OK if not failed else EXIT_FAIL


def _target(text: str, discovery: feed.Discovery, candidates: list[feed.Server]) -> feed.Server | None:
    """Manual selection: a number from the printed table, an IP, or ip:port."""
    text = (text or "").strip()
    if not text:
        return None
    picked = select.pick(candidates, text) or select.pick(discovery.servers, text)
    if picked is not None:
        return picked

    host, _, port_text = text.partition(":")
    try:
        ipaddress.IPv4Address(host.strip())
    except ValueError:
        return None
    host = host.strip()
    for server in discovery.servers:
        if server.ip == host:
            return server
    port = feed.FALLBACK_PORT
    if port_text:
        try:
            port = int(port_text)
        except ValueError:
            return None
    return feed.Server(hostname=host, ip=host, country_long="", country_short="??", se_port=port)


def _record_session(store, settings, server: feed.Server, verification: Verification) -> None:
    payload = {
        "ip": server.ip,
        "port": server.se_port,
        "country_short": server.country_short,
        "country_long": server.country_long,
        "account": settings.account_name,
        "started_at": time.time(),
        "adapter_ip": verification.adapter_ip,
        "egress_ip": verification.egress_ip,
        "baseline_ip": verification.baseline_ip,
    }
    previous = state.load_session(store) or {}
    if previous.get("ipv6_blocked"):
        payload["ipv6_blocked"] = previous["ipv6_blocked"]
    state.save_session(store, payload)


def _announce(server: feed.Server, verification: Verification, log: Log) -> None:
    egress = verification.egress_ip or "unknown"
    if verification.egress_matches_server:
        relation = f"{egress}  (matches server)"
    else:
        relation = f"{egress}  (shared NAT; server {server.ip})"
    rows = [
        ui.kv("adapter", verification.adapter_ip or "-"),
        ui.kv("egress", relation),
        ui.kv("default route", verification.default_route or "unknown"),
        ui.kv("baseline", verification.baseline_ip or "unknown"),
        ui.kv("log", str(log.path)),
    ]
    footer = None
    if not verification.egress_matches_server:
        footer = "VPNGate exits through a shared pool; verified by adapter + route + egress"
    print()
    print(ui.panel(
        f"{ui.badge('connected')}  {ui.paint(server.label(), 'bold')}",
        rows,
        footer=footer,
    ))


def _attempt(
    settings: config.Settings,
    log: Log,
    blacklist: Blacklist,
    servers: list[feed.Server],
    *,
    attempts: int,
    baseline: str | None = None,
) -> tuple[feed.Server, Verification] | None:
    """Try candidates in order; blacklist every failure; return the first verified one."""
    total = min(len(servers), max(1, attempts))
    for index, server in enumerate(servers[:total], 1):
        hint = (
            f"{server.latency_ms:.0f} ms"
            if server.latency_ms is not None
            else f"{server.sessions} sessions"
        )
        print(ui.step(
            f"attempting {ui.paint(server.label(), 'bold')}  "
            f"{ui.hint(hint)}  ({index}/{total})"
        ))
        try:
            verification = SoftEtherDriver(settings, log=log).start(server, baseline=baseline)
        except (TunnelError, VpncmdError) as exc:
            blacklist.add(server.ip, "connect failed")
            log.warn(f"connect: {server.ip} failed: {exc}")
            print(ui.note(f"{ui.paint('failed:', 'bright_red')} {exc}"))
            continue
        return server, verification
    return None


def _candidate_fetcher(args, settings, store, log):
    """Probed, ranked candidates for one sweep; `refresh` re-reads both feeds."""
    def fetch(refresh: bool) -> list[feed.Server]:
        discovery, _countries, servers = _candidates(
            args, settings, store, log, force=refresh
        )
        if not servers:
            return []
        pool = select.sort_by(servers, "score")[: max(1, args.top)]
        return select.rank(probe.probe_settings(pool, settings))
    return fetch


def _session_baseline(settings, store) -> str | None:
    """The pre-tunnel egress, kept across a re-connect on a live tunnel.

    Without this, `connect` on an already-connected host would measure the
    tunnel's own exit as the "baseline" and verify trivially.
    """
    if not netutil.adapter_ipv4(settings.nic_name):
        return None
    previous = state.load_session(store) or {}
    baseline = previous.get("baseline_ip")
    return str(baseline) if baseline else None


def _block_ipv6(settings, store, log) -> bool:
    """Keep IPv6 inside the tunnel: every app, not just the browser.

    One firewall rule, one Administrator prompt, reversed by `disconnect`.
    A declined prompt leaves the tunnel up and the leak reported.
    """
    ok, detail = guard.contain(log)
    if ok:
        print(ui.ok(detail) + ui.hint("  |  restored by `vpngate disconnect`"))
        log.info(f"ipv6: {detail}")
    else:
        print(ui.warn(detail), file=sys.stderr)
        print(
            ui.note("IPv6 traffic still leaves outside the tunnel; `vpngate leak` shows it"),
            file=sys.stderr,
        )
        log.warn(f"ipv6: {detail}")
    return ok


def cmd_connect(args) -> int:
    settings = config.load()
    store, log = Store(), Log()
    lock = state.InstanceLock(store)
    if not lock.acquire("watch" if args.watch else "connect"):
        holder = lock.holder() or {}
        print(ui.fail(
            f"another vpngate process owns the tunnel (pid {holder.get('pid')}, "
            f"{holder.get('purpose')}); use `vpngate status` or stop that process."
        ), file=sys.stderr)
        return EXIT_FAIL
    try:
        return _connect(args, settings, store, log)
    finally:
        lock.release()


def _connect(args, settings, store, log) -> int:
    blacklist = Blacklist(store, settings.blacklist_ttl)
    want_block = (
        bool(args.block_ipv6) if args.block_ipv6 is not None else settings.block_ipv6
    )
    baseline = _session_baseline(settings, store)

    print(ui.banner(
        "vpngate connect" + (" --watch" if args.watch else ""),
        "find, verify and hold a VPNGate relay",
    ))
    print()

    if args.watch:
        supervisor = session.Supervisor(
            settings,
            store,
            log,
            candidates=_candidate_fetcher(args, settings, store, log),
        )
        if want_block:
            supervisor.on_connected = lambda server, verification: _block_ipv6(
                settings, store, log
            )
        print(ui.hint(
            f"watch: check every {settings.watchdog_interval}s, "
            f"{settings.watchdog_failures} strike(s) -> blacklist + next node; "
            "Ctrl+C leaves the tunnel connected"
        ))
        print()
        outcome = supervisor.run()
        if outcome.reason == "interrupted":
            return EXIT_OK
        print(ui.fail(f"{outcome.reason}; log: {log.path}"), file=sys.stderr)
        return EXIT_FAIL

    discovery, countries, servers = _candidates(args, settings, store, log)

    if args.server:
        server = _target(args.server, discovery, servers)
        if server is None:
            print(ui.fail(f"no candidate matches --server {args.server!r}"), file=sys.stderr)
            return EXIT_FAIL
        if not server.se_port:
            print(
                ui.fail(f"{server.ip} has no SoftEther port in today's feed; pick another node."),
                file=sys.stderr,
            )
            return EXIT_FAIL
        outcome = _attempt(
            settings, log, blacklist, [server], attempts=1, baseline=baseline
        )
        if outcome is None:
            print(
                ui.fail(
                    f"{server.label()}; blacklisted {server.ip} for "
                    f"{settings.blacklist_ttl // 60} min; log: {log.path}"
                ),
                file=sys.stderr,
            )
            return EXIT_FAIL
        chosen, verification = outcome
        _record_session(store, settings, chosen, verification)
        _announce(chosen, verification, log)
        if want_block:
            _block_ipv6(settings, store, log)
        return EXIT_OK

    # -- auto-select: filter -> probe -> rank -> connect the best -------------
    scope = ", ".join(countries) if countries else "any country"
    if not servers:
        print(
            ui.fail(f"no candidate node for {scope}. Try --country, --fastest or --refresh."),
            file=sys.stderr,
        )
        return EXIT_FAIL
    _warn(discovery)

    pool = select.sort_by(servers, "score")[: max(1, args.top)]
    print(ui.step(
        f"{len(servers)} node(s) for {ui.paint(scope, 'bold')}; "
        f"probing the best {len(pool)} ..."
    ))
    started = time.time()
    ranked = select.rank(probe.probe_settings(pool, settings))
    print(ui.note(
        f"reachable {len(ranked)}/{len(pool)} in {time.time() - started:.1f}s"
    ))
    if not ranked:
        print(
            ui.fail("no node answered on its SoftEther port. Try another country or --refresh."),
            file=sys.stderr,
        )
        return EXIT_FAIL

    if args.interactive:
        rows = [
            [
                str(index),
                server.endpoint,
                server.country_short,
                f"{server.latency_ms:.0f} ms" if server.latency_ms is not None else "-",
                _mbps(server.speed_bps),
                str(server.sessions),
                f"{server.score:,}",
            ]
            for index, server in enumerate(ranked, 1)
        ]
        print(_table(
            ["#", "endpoint", "cc", "latency", "speed", "sessions", "score"],
            rows,
            right={0, 3, 4, 5, 6},
        ))
        try:
            choice = input(f"pick 1-{len(ranked)} (Enter = 1): ").strip()
        except EOFError:
            choice = ""
        server = select.pick(ranked, choice or "1")
        if server is None:
            print(ui.fail(f"invalid choice {choice!r}"), file=sys.stderr)
            return EXIT_FAIL
        outcome = _attempt(settings, log, blacklist, [server], attempts=1)
    else:
        attempts = args.attempts if args.attempts is not None else settings.connect_attempts
        outcome = _attempt(
            settings, log, blacklist, ranked, attempts=attempts, baseline=baseline
        )

    if outcome is None:
        print(
            ui.fail(
                f"all attempts failed; blacklisted for "
                f"{settings.blacklist_ttl // 60} min. log: {log.path}"
            ),
            file=sys.stderr,
        )
        return EXIT_FAIL

    chosen, verification = outcome
    _record_session(store, settings, chosen, verification)
    _announce(chosen, verification, log)
    if want_block:
        _block_ipv6(settings, store, log)
    return EXIT_OK


def _status_snapshot(settings, store, log):
    """Everything `status` prints, read once: connected is OS truth."""
    session = state.load_session(store)
    driver = SoftEtherDriver(settings, log=log)

    baseline = session.get("baseline_ip") if session else None
    verification = driver.inspect(baseline=baseline)
    connected = bool(verification.adapter_ip)
    uptime = None
    if session and session.get("started_at"):
        try:
            uptime = max(0.0, time.time() - float(session["started_at"]))
        except (TypeError, ValueError):
            uptime = None

    payload = {
        "connected": connected,
        "verified": verification.ok,
        "uptime_seconds": round(uptime) if uptime is not None else None,
        "server": None if not session else {
            "ip": session.get("ip"),
            "port": session.get("port"),
            "country": session.get("country_short"),
            "endpoint": f"{session.get('ip')}:{session.get('port')}",
        },
        "adapter_ip": verification.adapter_ip,
        "egress_ip": verification.egress_ip,
        "baseline_ip": verification.baseline_ip,
        "egress_matches_server": verification.egress_matches_server,
        "default_route": verification.default_route,
        "watching": bool(session and session.get("watching")),
        "failovers": session.get("failovers") if session else None,
        "last_check": session.get("last_check") if session else None,
        "ipv6_blocked": (session.get("ipv6_blocked") if session else None) or [],
        "ipv6_contained": guard.rule_present(),
        "watchdog": _watchdog_info(store),
    }
    return payload, session, verification, uptime, connected


def _render_status(payload, verification, uptime, connected, settings) -> str:
    server = payload["server"] or {}
    if connected and verification.ok:
        state_name = "connected"
    elif connected:
        state_name = "unverified"
    else:
        state_name = "disconnected"

    headline = ui.badge(state_name)
    if server:
        headline += "  " + ui.paint(
            f"{server.get('country') or '??'}  {server.get('endpoint')}", "bold"
        )

    if not connected:
        rows = [
            ui.kv("adapter", f"'{settings.nic_name}': no address"),
            ui.kv("egress", verification.egress_ip or "unknown"),
            ui.kv("route", verification.default_route or "unknown"),
        ]
        if server:
            rows.append(ui.kv(
                "last", f"{server.get('country') or '??'} {server.get('endpoint')}"
            ))
        stale_v6 = bool(payload.get("ipv6_contained"))
        if stale_v6:
            rows.append(ui.kv(
                "ipv6", "still blocked by our firewall rule from a previous session"
            ))
        return ui.panel(
            headline, rows,
            footer=("run `vpngate disconnect` to restore IPv6" if stale_v6
                    else "connect: py -3 -m vpngate connect --country JP"),
        )

    rows = []
    if uptime is not None:
        rows.append(ui.kv("uptime", ui.duration(uptime)))
    rows.append(ui.kv("adapter", payload["adapter_ip"] or "-"))
    egress = payload["egress_ip"] or "unknown"
    if server.get("ip"):
        relation = (
            "matches server" if payload["egress_matches_server"]
            else f"shared NAT; server {server['ip']}"
        )
        egress = f"{egress}  ({relation})"
    rows.append(ui.kv("egress", egress))
    rows.append(ui.kv("default route", verification.default_route or "unknown"))
    if payload["baseline_ip"]:
        rows.append(ui.kv("baseline", payload["baseline_ip"]))
    watchdog = payload["watchdog"]
    if watchdog:
        rows.append(ui.kv(
            "watchdog",
            f"running  pid {watchdog['pid']} ({watchdog['purpose']})  "
            f"failovers {payload['failovers'] or 0}"
        ))
    elif payload["watching"]:
        rows.append(ui.kv(
            "watchdog", f"not running  failovers {payload['failovers'] or 0}"
        ))
    if payload["last_check"]:
        try:
            last = time.strftime("%H:%M:%S", time.localtime(float(payload["last_check"])))
        except (TypeError, ValueError, OSError):
            last = "?"
        rows.append(ui.kv("last check", last))
    if payload["ipv6_blocked"]:
        rows.append(ui.kv("ipv6", f"disabled on {', '.join(payload['ipv6_blocked'])}"))
    rows.append(ui.kv(
        "ipv6 tunnel",
        "contained by firewall: every app is inside the tunnel"
        if payload.get("ipv6_contained")
        else "NOT contained: IPv6 bypasses the tunnel (run `vpngate leak`)",
    ))

    footer = None
    if not verification.ok:
        footer = "not verified: " + (
            "adapter down" if not verification.adapter_up
            else "default route is not the tunnel" if not verification.full_tunnel
            else "egress did not change from the baseline"
        )
    return ui.panel(headline, rows, footer=footer)


def _status_loop(settings, store, log, args) -> int:
    interval = max(1, args.interval)
    print(ui.hint(
        f"vpngate status --watch  |  refreshing every {interval}s  |  Ctrl+C to stop"
    ))
    line = ui.StatusLine()
    try:
        while True:
            payload, _session, verification, uptime, connected = _status_snapshot(
                settings, store, log
            )
            ui.clear_screen()
            print(_render_status(payload, verification, uptime, connected, settings))
            for remaining in range(interval, 0, -1):
                line.update(ui.hint(f"next refresh in {remaining}s  |  Ctrl+C to stop"))
                time.sleep(1)
            line.close()
    except KeyboardInterrupt:
        line.close()
        print("\nstopped")
        return EXIT_OK


def cmd_status(args) -> int:
    settings = config.load()
    store, log = Store(), Log()

    if args.json:
        payload, _session, _verification, _uptime, connected = _status_snapshot(
            settings, store, log
        )
        print(json.dumps(payload, indent=2))
        return EXIT_OK if connected else EXIT_FAIL

    if args.watch:
        return _status_loop(settings, store, log, args)

    payload, _session, verification, uptime, connected = _status_snapshot(
        settings, store, log
    )
    print(_render_status(payload, verification, uptime, connected, settings))
    return EXIT_OK if connected else EXIT_FAIL


def _watchdog_info(store) -> dict | None:
    holder = state.InstanceLock(store).holder()
    if not holder:
        return None
    return {
        "pid": holder.get("pid"),
        "purpose": holder.get("purpose"),
        "started_at": holder.get("started_at"),
    }


def cmd_leak(args) -> int:
    settings = config.load()
    store, log = Store(), Log()
    record = state.load_session(store) or {}

    if args.unblock_ipv6:
        aliases = list(record.get("ipv6_blocked") or [])
        ok, detail = guard.release(log)
        if detail:
            print(detail, file=sys.stderr if not ok else sys.stdout)
        if not aliases:
            return EXIT_OK if ok else EXIT_FAIL
        try:
            restored, errors = leaks.unblock_ipv6(aliases)
        except leaks.LeakError as exc:
            print(f"! IPv6 not restored: {exc}", file=sys.stderr)
            return EXIT_FAIL
        if restored:
            record["ipv6_blocked"] = [a for a in aliases if a not in restored]
            if record["ipv6_blocked"]:
                state.save_session(store, record)
            else:
                record.pop("ipv6_blocked", None)
                state.save_session(store, record)
            print(f"IPv6 re-enabled on {', '.join(restored)}")
        for error in errors:
            print(f"! {error}", file=sys.stderr)
        return EXIT_OK if not errors else EXIT_FAIL

    report = leaks.check(settings, log=log)
    if not report.connected:
        message = "not connected: connect first, then check for leaks"
        if args.json:
            print(json.dumps({**report.to_dict(), "error": message}, indent=2))
        else:
            print(message, file=sys.stderr)
        return EXIT_UNAVAILABLE

    if args.block_ipv6:
        if _block_ipv6(settings, store, log):
            v6, v6_url = leaks.ipv6_egress()
            report.ipv6_egress, report.ipv6_egress_url = v6, v6_url
    report.ipv6_blocked = list(record.get("ipv6_blocked") or [])

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return EXIT_OK if report.ok else EXIT_FAIL

    print(
        f"leak check  |  adapter {report.adapter_ip} on '{report.nic_name}', "
        f"default route via '{report.default_route}'"
    )
    if netutil.alias_matches(report.default_route or "", report.nic_name):
        print(f"DNS  {ui.paint('[ OK ]', 'green')} default route is the tunnel")
    else:
        print(f"DNS  {ui.paint('[WARN]', 'yellow')} default route is NOT the tunnel: traffic is not tunnelled")
    if report.dns_leak:
        print(f"     {ui.paint('[LEAK]', 'bright_red')} the tunnel pushed no resolver: the ISP resolver is in use")
    else:
        print(f"     tunnel resolvers: {', '.join(report.vpn_dns)}")
    for answer in report.dns_answers:
        if answer.answered:
            ips = f", {len(answer.ips)} A record(s)" if answer.ips else ""
            print(f"     {answer.server} answered in {answer.ms:.0f} ms on '{answer.adapter}'{ips}")
        else:
            print(f"     {answer.server} silent on '{answer.adapter}'")
    if report.isp_dns_answered:
        print(
            "     note: ISP resolver(s) still answer directly (reachable is not the same as used); "
            "the tunnel resolver order above is what Windows uses"
        )

    if report.ipv6_leak:
        print(f"IPv6 {ui.paint('[LEAK]', 'bright_red')} egress {report.ipv6_egress} via {report.ipv6_egress_url}: bypasses the tunnel")
        for alias, address in report.ipv6_global:
            print(f"     '{alias}' holds {address}")
        if report.ipv6_blocked:
            print(f"     blocked on: {', '.join(report.ipv6_blocked)}")
        else:
            print(
                "     fix: run `vpngate leak --block-ipv6` (one Administrator prompt) "
                "or reconnect; `vpngate disconnect` reverses it"
            )
    else:
        print(f"IPv6 {ui.paint('[ OK ]', 'green')} no IPv6 egress while the tunnel is up")
        for alias, address in report.ipv6_global:
            print(f"     '{alias}' holds {address} (no IPv6 route out)")

    verdict = ui.ok("no leaks") if report.ok else ui.fail("LEAKS FOUND")
    print(f"\n{verdict}")
    return EXIT_OK if report.ok else EXIT_FAIL


def cmd_disconnect(args) -> int:
    settings = config.load()
    store, log = Store(), Log()
    holder = state.InstanceLock(store).holder()
    if holder and int(holder.get("pid") or 0) != os.getpid() and not args.force:
        print(
            f"a vpngate watcher is running (pid {holder.get('pid')}) and would reconnect; "
            "stop it first or use `disconnect --force`.",
            file=sys.stderr,
        )
        return EXIT_FAIL

    record = state.load_session(store) or {}
    report = SoftEtherDriver(settings, log=log).stop()
    v6_ok, v6_detail = guard.release(log)
    if v6_detail:
        print((ui.ok(v6_detail) if v6_ok else ui.warn(v6_detail)))
    blocked = list(record.get("ipv6_blocked") or [])
    if blocked:
        try:
            restored, errors = leaks.unblock_ipv6(blocked)
        except leaks.LeakError as exc:
            restored, errors = [], [str(exc)]
        if restored:
            print(ui.ok(f"IPv6 re-enabled on {', '.join(restored)}"))
        for error in errors:
            print(ui.warn(f"IPv6 still disabled: {error}"), file=sys.stderr)
    state.clear_session(store)
    print(ui.ok("disconnected" + (f"  |  {report}" if report else "")))
    if "no IPv4 default route" in report:
        print(
            ui.warn("no IPv4 default route on a physical adapter - reconnect the network"),
            file=sys.stderr,
        )
        return EXIT_FAIL
    return EXIT_OK


def cmd_ui(args) -> int:
    """Open the desktop app: WebView2 window, tray icon, notifications.

    ``--classic`` keeps the original Tkinter window available; it is stdlib-only
    and still useful on a machine without the WebView2 runtime.
    """
    if getattr(args, "classic", False):
        try:
            from . import gui
        except ImportError as exc:
            print(ui.fail(f"the classic window needs Tkinter: {exc}"), file=sys.stderr)
            print(
                ui.hint("Windows and macOS Pythons ship it; on Linux install python3-tk"),
                file=sys.stderr,
            )
            return EXIT_FAIL
        return gui.main()
    return cmd_desktop(args)


def cmd_desktop(args) -> int:
    """The packaged app path: see vpngate/desktop.py."""
    extra: list[str] = []
    for flag in ("minimized", "web_only", "selftest"):
        if getattr(args, flag, False):
            extra.append("--" + flag.replace("_", "-"))
    try:
        from . import desktop
    except ImportError as exc:
        print(ui.fail(f"the desktop app needs pywebview: {exc}"), file=sys.stderr)
        print(
            ui.hint("install it with: py -3 -m pip install pywebview  "
                    "(or run `vpngate ui --classic` for the Tk window)"),
            file=sys.stderr,
        )
        return EXIT_FAIL
    return desktop.main(extra)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vpngate",
        description="Find, test and connect to VPNGate free relays (SoftEther client).",
    )
    parser.add_argument("--version", action="version", version=f"vpngate {__version__}")
    parser.add_argument(
        "--color", choices=["auto", "always", "never"], default="auto",
        help="terminal colour: auto (TTY only), always, never (default auto)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doctor = sub.add_parser("doctor", help="preflight: service, vpncmd, NIC, admin, feed")
    p_doctor.add_argument("--json", action="store_true")
    p_doctor.set_defaults(func=cmd_doctor)

    p_list = sub.add_parser("list", help="list candidate nodes from the feed")
    p_list.add_argument("--country", action="append", metavar="CC|NAME", help="filter, repeatable")
    p_list.add_argument("--limit", type=int, default=15)
    p_list.add_argument("--sort", choices=["latency", "score", "sessions", "speed"], default="score")
    p_list.add_argument("--refresh", action="store_true", help="ignore the feed cache")
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_test = sub.add_parser("test", help="probe candidates and print measured latency")
    p_test.add_argument("--country", action="append", metavar="CC|NAME", help="filter, repeatable")
    p_test.add_argument("--top", type=int, default=20, help="probe at most N nodes")
    p_test.add_argument("--refresh", action="store_true")
    p_test.add_argument("--json", action="store_true")
    p_test.set_defaults(func=cmd_test)

    p_servers = sub.add_parser("servers", help="feed health and per-country counts")
    p_servers.add_argument("--refresh", action="store_true")
    p_servers.add_argument("--json", action="store_true")
    p_servers.set_defaults(func=cmd_servers)

    p_connect = sub.add_parser(
        "connect", help="connect automatically (probe + rank), or to one node with --server"
    )
    p_connect.add_argument(
        "--server", metavar="N|IP[:PORT]",
        help="manual: number from the candidate table, an IP, or ip:port",
    )
    p_connect.add_argument(
        "--fastest", action="store_true",
        help="ignore preferred countries and pick the fastest node anywhere",
    )
    p_connect.add_argument(
        "--interactive", action="store_true",
        help="print the probed table and pick by number (Enter = best)",
    )
    p_connect.add_argument("--country", action="append", metavar="CC|NAME", help="filter, repeatable")
    p_connect.add_argument("--top", type=int, default=15, help="probe at most N nodes (default 15)")
    p_connect.add_argument(
        "--attempts", type=int, default=None,
        help="nodes to try before giving up (default from connect_attempts)",
    )
    p_connect.add_argument("--refresh", action="store_true", help="ignore the feed cache")
    p_connect.add_argument(
        "--watch", action="store_true",
        help="stay connected: watchdog, blacklist, fail over to another node by itself",
    )
    p_connect.add_argument(
        "--block-ipv6", dest="block_ipv6", action="store_true", default=None,
        help="keep IPv6 inside the tunnel while connected (default from block_ipv6)",
    )
    p_connect.add_argument(
        "--no-block-ipv6", dest="block_ipv6", action="store_false",
        help="leave IPv6 alone: browsers will bypass the tunnel over IPv6",
    )
    p_connect.set_defaults(func=cmd_connect)

    p_leak = sub.add_parser("leak", help="DNS and IPv6 leak check while connected")
    p_leak.add_argument("--json", action="store_true")
    p_leak.add_argument(
        "--block-ipv6", action="store_true",
        help="keep IPv6 inside the tunnel now (one Administrator prompt)",
    )
    p_leak.add_argument(
        "--unblock-ipv6", action="store_true",
        help="remove the IPv6 block and restore full IPv6",
    )
    p_leak.set_defaults(func=cmd_leak)

    p_status = sub.add_parser("status", help="connection state, adapter, egress, uptime")
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument(
        "--watch", action="store_true",
        help="keep a live status panel on screen until Ctrl+C",
    )
    p_status.add_argument(
        "--interval", type=int, default=5, metavar="SECONDS",
        help="refresh interval for --watch (default 5s)",
    )
    p_status.set_defaults(func=cmd_status)

    p_ui = sub.add_parser(
        "ui", help="open the desktop app: WebView2 window, tray icon, notifications"
    )
    p_ui.add_argument(
        "--classic", action="store_true",
        help="use the original stdlib Tkinter window instead of the desktop app",
    )
    p_ui.add_argument("--minimized", action="store_true", help="start in the notification area")
    p_ui.set_defaults(func=cmd_ui)

    p_desktop = sub.add_parser(
        "desktop", help="same as `ui`: the app window plus the tray icon"
    )
    p_desktop.add_argument("--minimized", action="store_true", help="start in the notification area")
    p_desktop.add_argument("--web-only", action="store_true",
                           help="open the UI in the default browser instead of WebView2")
    p_desktop.add_argument("--selftest", action="store_true",
                           help="verify window, page and API, then quit")
    p_desktop.set_defaults(func=cmd_desktop)

    p_disconnect = sub.add_parser("disconnect", help="idempotent teardown; restores routes")
    p_disconnect.add_argument(
        "--force", action="store_true", help="disconnect even when a watcher is running"
    )
    p_disconnect.set_defaults(func=cmd_disconnect)

    return parser


def main(argv: list[str] | None = None) -> int:
    _console_setup()
    parser = build_parser()
    args = parser.parse_args(argv)
    ui.configure(getattr(args, "color", "auto"))
    try:
        return int(args.func(args))
    except feed.FeedError as exc:
        print(ui.fail(f"feed error: {exc}"), file=sys.stderr)
        print(
            ui.hint("the feed and cache are both unavailable; check connectivity, then retry"),
            file=sys.stderr,
        )
        return EXIT_FAIL
    except VpncmdError as exc:
        print(ui.fail(f"vpncmd error: {exc}"), file=sys.stderr)
        return EXIT_FAIL
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
