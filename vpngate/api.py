"""Control surface for the desktop app: one Hub behind the window and the tray.

The UI never touches the tunnel itself. It calls these methods (over loopback
HTTP) and the Hub runs the same code paths as the CLI:

* ``connect``  -> ``session.Supervisor`` (stay connected, failover) or a
                  one-shot filter -> probe -> rank -> verify;
* ``disconnect`` -> stop the supervisor, tear the tunnel down, restore IPv6;
* everything else is read-only: status, traffic, feed, doctor, leak check.

Two rules make the UI feel instant without lying about state:

* **status is polled in the background** (an egress check is an HTTPS request,
  the IPv6 rule check is a PowerShell spawn) and readers get the last snapshot;
* **every long action is a thread** and reports through ``op``/``notice``, so a
  45 s connect never blocks a request.

Notifications are emitted as events so the shell can toast them.
"""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, fields
from pathlib import Path
from types import SimpleNamespace

from . import __version__, autostart, config, feed, guard, leaks, netutil, probe, select
from . import session, state, traffic, updates
from .softether import SoftEtherDriver, TunnelError, doctor
from .state import Blacklist, Log, Store
from .vpncmd import VpncmdError

CONNECT_POOL = 15
STATUS_INTERVAL = 5.0
SERVER_LIMIT = 300


def _to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"expected true or false, got {value!r}")


def _to_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [part.strip() for part in value.replace(";", ",").split(",")]
        return [part.upper() for part in parts if part]
    if isinstance(value, (list, tuple)):
        return [str(part).strip().upper() for part in value if str(part).strip()]
    raise ValueError("expected a list of country codes")


class Hub:
    """Thread-safe facade over the VPN brain for the GUI, tray and CLI."""

    def __init__(self, *, on_event=None) -> None:
        self.settings = config.load()
        self.store = Store()
        self.log = Log(self.store)
        self.on_event = on_event
        self._lock = threading.RLock()
        self._notice: dict = {"id": 0, "kind": "", "text": ""}
        self._op = ""
        self._op_detail = ""
        self._thread: threading.Thread | None = None
        self._supervisor: session.Supervisor | None = None
        self._meter = traffic.RateMeter(history=90)
        self._sample = traffic.Sample()
        self._latency: dict[str, float] = {}
        self._status: dict = {"connected": False, "state": "disconnected"}
        self._status_at = 0.0
        self._ipv6_contained: bool | None = None
        self._ipv6_at = 0.0
        self._discovery: feed.Discovery | None = None
        self._discovery_at = 0.0
        self._discovery_lock = threading.Lock()
        self._probe_at = 0.0
        self._running = False
        self._update: dict | None = None
        self._update_checking = False
        # Last relay this Hub put the tunnel on, so a failover can be announced
        # as a switch (with both countries) instead of a fresh connect.
        self._last_server: dict | None = None
        self._fallback_country = ""
        self._fastest: dict = {"id": 0, "at": 0.0, "action": "", "detail": ""}
        self._fastest_running = False

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        # No synchronous first poll: an egress check plus two PowerShell spawns
        # would delay the window. The loop fills this in a second or two; until
        # then readers get a complete placeholder, not a dict with missing keys.
        with self._lock:
            self._status = {
                "connected": False,
                "verified": False,
                "state": "connecting",
                "op": "",
                "uptime_seconds": None,
                "server": None,
                "adapter_ip": None,
                "egress_ip": None,
                "baseline_ip": None,
                "egress_matches_server": False,
                "default_route": None,
                "full_tunnel": False,
                "watching": False,
                "failovers": None,
                "last_check": None,
                "ipv6_contained": False,
                "watchdog": None,
                "latency_ms": None,
            }
        threading.Thread(target=self._status_loop, name="vpngate-status", daemon=True).start()
        threading.Thread(target=self._traffic_loop, name="vpngate-traffic", daemon=True).start()
        if getattr(self.settings, "check_updates", True):
            threading.Thread(target=self._update_worker, name="vpngate-update", daemon=True).start()
        # Warm the feed for the country pickers and the tray menu without
        # making the window wait for vpngate.net.
        threading.Thread(target=self._warm_feed, name="vpngate-feed", daemon=True).start()

    def stop(self) -> None:
        self._running = False
        supervisor = self._supervisor
        if supervisor is not None:
            supervisor.request_stop()

    # -- background loops ------------------------------------------------
    def _status_loop(self) -> None:
        while self._running:
            try:
                self._refresh_status()
            except Exception as exc:  # never let a poll kill the app
                self.log.warn(f"ui: status poll failed: {exc}")
            time.sleep(STATUS_INTERVAL)

    def _traffic_loop(self) -> None:
        while self._running:
            try:
                counters = traffic.read_counters(self.settings.nic_name)
                sample = self._meter.update(counters, interface=self.settings.nic_name)
                with self._lock:
                    self._sample = sample
            except Exception:
                pass
            time.sleep(1.0)

    def _refresh_status(self, force: bool = False) -> dict:
        now = time.time()
        if not force and now - self._status_at < 1.0:
            return self._status
        record = state.load_session(self.store) or {}
        baseline = record.get("baseline_ip")
        driver = SoftEtherDriver(self.settings, log=self.log)
        try:
            verification = driver.inspect(baseline=baseline)
        except Exception:
            verification = None

        uptime = None
        if record.get("started_at"):
            try:
                uptime = max(0.0, now - float(record["started_at"]))
            except (TypeError, ValueError):
                uptime = None

        connected = bool(verification and verification.adapter_ip)
        verified = bool(verification and verification.ok)
        server_ip = record.get("ip")
        payload = {
            "connected": connected,
            "verified": verified,
            "state": self._state_name(connected, verified),
            "uptime_seconds": round(uptime) if uptime is not None else None,
            "server": None if not server_ip else {
                "ip": server_ip,
                "port": record.get("port"),
                "country": record.get("country_short"),
                "country_long": record.get("country_long"),
                "endpoint": f"{server_ip}:{record.get('port')}",
            },
            "adapter_ip": verification.adapter_ip if verification else None,
            "egress_ip": verification.egress_ip if verification else None,
            "baseline_ip": verification.baseline_ip if verification else baseline,
            "egress_matches_server": bool(verification and verification.egress_matches_server),
            "default_route": verification.default_route if verification else None,
            "full_tunnel": bool(verification and verification.full_tunnel),
            "watching": bool(record.get("watching")),
            "failovers": record.get("failovers"),
            "last_check": record.get("last_check"),
            "ipv6_contained": self._contained(),
            "watchdog": self._watchdog(),
            "latency_ms": self._latency.get(str(server_ip)) if server_ip else None,
            "op": self._op,
        }
        with self._lock:
            self._status = payload
            self._status_at = now
        return payload

    def _state_name(self, connected: bool, verified: bool) -> str:
        if self._op == "connecting":
            return "connecting"
        if connected and verified:
            return "connected"
        if connected:
            return "verifying"
        if self._op == "disconnecting":
            return "disconnecting"
        return "disconnected"

    def _contained(self) -> bool:
        """The IPv6 firewall check spawns PowerShell, so hold it for 10 s."""
        now = time.time()
        if self._ipv6_contained is None or now - self._ipv6_at > 10.0:
            try:
                self._ipv6_contained = guard.rule_present()
            except Exception:
                self._ipv6_contained = False
            self._ipv6_at = now
        return bool(self._ipv6_contained)

    def _watchdog(self) -> dict | None:
        holder = state.InstanceLock(self.store).holder()
        if not holder:
            return None
        return {
            "pid": holder.get("pid"),
            "purpose": holder.get("purpose"),
            "started_at": holder.get("started_at"),
        }

    # -- events / notices ------------------------------------------------
    def _notice_set(self, kind: str, text: str) -> None:
        with self._lock:
            self._notice = {
                "id": self._notice.get("id", 0) + 1,
                "kind": kind,
                "text": text,
            }

    def _emit(self, kind: str, text: str, payload: dict | None = None) -> None:
        """A user-visible state change: in-page notice plus a Windows toast."""
        self._notice_set(kind, text)
        if self.on_event is not None:
            try:
                self.on_event({"type": kind, "text": text, **(payload or {})})
            except Exception:
                pass

    def _set_op(self, op: str, detail: str = "") -> None:
        with self._lock:
            self._op = op
            self._op_detail = detail

    # -- status for the UI ----------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            status = dict(self._status)
            notice = dict(self._notice)
            sample = self._sample
            op, detail = self._op, self._op_detail
        return {
            "version": __version__,
            "admin": netutil.is_admin(),
            "op": op,
            "op_detail": detail,
            "notice": notice,
            "status": status,
            "traffic": {
                "rx_bps": round(sample.rx_bps, 1),
                "tx_bps": round(sample.tx_bps, 1),
                "rx_total": sample.rx_total,
                "tx_total": sample.tx_total,
                "rx_series": [round(v, 1) for v in sample.rx_series],
                "tx_series": [round(v, 1) for v in sample.tx_series],
                "available": sample.available,
                "interface": sample.interface,
            },
            "settings": asdict(self.settings),
            "autostart": autostart.is_enabled(),
            "blacklist_size": len(Blacklist(self.store, self.settings.blacklist_ttl).entries()),
            "log_path": str(self.log.path),
            "probed_at": self._probe_at,
            "update": dict(self._update) if self._update else None,
            "update_checking": self._update_checking,
            "fastest": dict(self._fastest),
        }

    # -- feed / servers ---------------------------------------------------
    def _discovery_now(self, refresh: bool = False) -> feed.Discovery:
        with self._discovery_lock:
            now = time.time()
            if refresh or self._discovery is None or now - self._discovery_at > 60.0:
                self._discovery = feed.discover(
                    self.settings, force=refresh, store=self.store, log=self.log
                )
                self._discovery_at = now
            return self._discovery

    def _warm_feed(self) -> None:
        try:
            self._discovery_now()
        except Exception as exc:
            self.log.warn(f"ui: feed warm-up failed: {exc}")

    def _filtered(self, countries, refresh: bool = False) -> list[feed.Server]:
        discovery = self._discovery_now(refresh)
        return select.filter_servers(
            discovery.servers,
            countries=list(countries or []),
            exclude=self.settings.exclude_countries,
            min_speed_mbps=self.settings.min_speed_mbps,
            max_sessions=self.settings.max_sessions,
            blacklist=Blacklist(self.store, self.settings.blacklist_ttl),
        )

    def servers(self, country: str = "", sort: str = "score", limit: int = SERVER_LIMIT,
                refresh: bool = False) -> dict:
        country = (country or "").strip()
        discovery = self._discovery_now(refresh)
        servers = self._filtered([country] if country else [], refresh=False)
        ordered = select.sort_by(servers, sort if sort in {"score", "latency", "sessions", "speed"} else "score")
        rows = []
        for server in ordered[: max(1, min(int(limit or SERVER_LIMIT), SERVER_LIMIT))]:
            rows.append({
                **server.to_dict(),
                "endpoint": server.endpoint,
                "speed_mbps": round(server.speed_mbps, 1),
                "latency_ms": self._latency.get(server.ip),
            })
        return {
            "warnings": discovery.warnings,
            "age_seconds": round(discovery.age, 1),
            "fetched_at": discovery.fetched_at,
            "total": len(servers),
            "all_total": len(discovery.servers),
            "servers": rows,
            "countries": [
                {"cc": cc, "name": name, "count": count}
                for cc, name, count in select.country_summary(discovery.servers)
            ],
        }

    def countries(self) -> dict:
        """Country pickers for the Overview page. Cache only: never blocks."""
        discovery = self._discovery
        if discovery is None:
            discovery = feed.cached(self.store)
            if discovery is not None:
                self._discovery = discovery
                self._discovery_at = time.time()
        if discovery is None:
            return {"countries": [], "age_seconds": None, "warnings": []}
        return {
            "countries": [
                {"cc": cc, "name": name, "count": count}
                for cc, name, count in select.country_summary(discovery.servers)
            ],
            "age_seconds": round(discovery.age, 1),
            "warnings": discovery.warnings,
        }

    def known_countries(self, limit: int = 10) -> list[tuple[str, str, int]]:
        """Countries from the feed already in memory; no I/O, so tray-safe."""
        discovery = self._discovery
        if discovery is None:
            return []
        try:
            return select.country_summary(discovery.servers)[:limit]
        except Exception:
            return []

    def ping(self, country: str = "", top: int = 24) -> dict:
        """Measure every shortlisted node on the physical path (the real ports)."""
        servers = self._filtered([country] if country else [])
        if not servers:
            return {"probed": 0, "reachable": 0, "servers": []}
        pool = select.sort_by(servers, "score")[: max(1, min(int(top or 24), 60))]
        ranked = select.rank(probe.probe_settings(pool, self.settings))
        with self._lock:
            for server in ranked:
                if server.latency_ms is not None:
                    self._latency[server.ip] = server.latency_ms
            self._probe_at = time.time()
        return {
            "probed": len(pool),
            "reachable": len(ranked),
            "servers": [
                {**server.to_dict(), "endpoint": server.endpoint,
                 "latency_ms": server.latency_ms}
                for server in ranked
            ],
        }

    # -- connect / disconnect ---------------------------------------------
    def busy(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def _spawn(self, target, *args) -> tuple[bool, str]:
        if self.busy():
            return False, "An action is already running."
        self._thread = threading.Thread(target=target, args=args, daemon=True)
        self._thread.start()
        return True, ""

    def connect(self, *, server: str | None = None, country: str = "",
                fastest: bool = False, watch: bool = True) -> tuple[bool, str]:
        if self.busy():
            return False, "An action is already running."
        country = (country or "").strip().upper()
        if not country and not fastest:
            country = (getattr(self.settings, "home_country", "") or "").upper()
        # No explicit teardown here: SoftEtherDriver.start() already stops a live
        # session before retargeting the account, and _session_baseline keeps the
        # pre-tunnel egress so verification cannot pass trivially.
        self._set_op("connecting", "Finding the best relay ...")
        ok, detail = self._spawn(self._connect_worker, {
            "server": server,
            "country": country,
            "fastest": fastest,
            "watch": watch,
        })
        if not ok:
            self._set_op("")
        return ok, detail

    def _connect_worker(self, request: dict) -> None:
        from .__main__ import _attempt, _record_session, _session_baseline, _target

        server_ip = (request.get("server") or "").strip()
        watch = bool(request.get("watch", True)) and not server_ip
        self._remember_session_server()
        lock = state.InstanceLock(self.store)
        acquired = lock.acquire("watch" if watch else "connect")
        try:
            if not acquired:
                holder = lock.holder() or {}
                self._emit(
                    "error",
                    f"Another VPnGate process owns the tunnel (pid {holder.get('pid')}).",
                )
                return
            if watch:
                self._watch(request)
                return

            if server_ip:
                self._set_op("connecting", f"Connecting to {server_ip} ...")
            else:
                self._set_op("connecting", "Probing relays ...")
            discovery = self._discovery_now()
            country = (request.get("country") or "").strip().upper()
            candidates = self._filtered([country] if country else [])
            if not candidates and country and not server_ip:
                # The selected country is a preference: when nothing there is
                # usable, take the fastest relay anywhere and say so.
                candidates = self._filtered([])
                if candidates:
                    self._emit(
                        "fallback",
                        f"No usable relay in {country} right now - "
                        "using the fastest relay anywhere instead.",
                    )
            if server_ip:
                target = _target(server_ip, discovery, candidates)
                if target is None:
                    self._emit("error", f"Nothing in today's feed matches {server_ip!r}.")
                    return
                pool = [target]
                attempts = 1
            else:
                if not candidates:
                    self._emit("error", "No candidate relay matches that country.")
                    return
                pool = select.sort_by(candidates, "score")[:CONNECT_POOL]
                self._set_op("connecting", f"Pinging {len(pool)} relays ...")
                pool = select.rank(probe.probe_settings(pool, self.settings))
                with self._lock:
                    for probed in pool:
                        if probed.latency_ms is not None:
                            self._latency[probed.ip] = probed.latency_ms
                if not pool:
                    self._emit("error", "No relay answered on its SoftEther port.")
                    return
                attempts = max(1, self.settings.connect_attempts)

            self._set_op("connecting", "Connecting ...")
            outcome = _attempt(
                self.settings, self.log,
                Blacklist(self.store, self.settings.blacklist_ttl),
                pool, attempts=attempts,
                baseline=_session_baseline(self.settings, self.store),
            )
            if outcome is None:
                self._emit("error", "Every relay refused or failed verification.")
                return
            chosen, verification = outcome
            _record_session(self.store, self.settings, chosen, verification)
            self._after_connected(chosen, verification)
            self._refresh_status(force=True)
        except (feed.FeedError, TunnelError, VpncmdError, OSError, ValueError) as exc:
            self.log.error(f"ui: connect failed: {exc}")
            self._emit("error", f"Connect failed: {exc}")
        finally:
            lock.release()
            self._set_op("")
            self._refresh_status(force=True)

    def _watch(self, request: dict) -> None:
        country = (request.get("country") or "").strip().upper()
        fastest = bool(request.get("fastest"))
        self._remember_session_server()

        def candidates(refresh: bool) -> list[feed.Server]:
            servers = self._filtered([] if fastest else ([country] if country else []), refresh)
            # A selected country is a preference, not a dead end: when nothing
            # there is usable, take the fastest relay anywhere and say so.
            if not servers and country and not fastest:
                servers = self._filtered([], refresh)
                if servers and self._fallback_country != country:
                    self._fallback_country = country
                    self._emit(
                        "fallback",
                        f"No usable relay in {country} right now - "
                        "using the fastest relay anywhere instead.",
                    )
            elif servers and self._fallback_country:
                self._fallback_country = ""
            scope = "any country" if fastest or not country else country
            if not servers:
                self._emit("warning", f"No result for {scope}; refetching the feed.")
                return []
            self._set_op("connecting", f"Pinging {min(len(servers), CONNECT_POOL)} relays ...")
            pool = select.sort_by(servers, "score")[:CONNECT_POOL]
            ranked = select.rank(probe.probe_settings(pool, self.settings))
            with self._lock:
                for probed in ranked:
                    if probed.latency_ms is not None:
                        self._latency[probed.ip] = probed.latency_ms
            return ranked

        supervisor = session.Supervisor(
            self.settings,
            self.store,
            self.log,
            candidates=candidates,
            better=self._better_relay,
            switch_interval=max(60, int(self.settings.fastest_check_interval or 300)),
        )
        supervisor.on_connected = self._after_connected
        self._supervisor = supervisor
        try:
            outcome = supervisor.run()
        finally:
            self._supervisor = None
            self._refresh_status(force=True)
        if outcome.reason == "interrupted":
            self._emit("info", "Stopped watching. The tunnel is still up.")
        elif outcome.server is None:
            self._emit("error", outcome.reason or "No relay could be reached.")

    def _remember_session_server(self) -> None:
        """Seed the switch tracker from the session left by a previous run."""
        record = state.load_session(self.store) or {}
        if record.get("ip"):
            self._last_server = {
                "ip": str(record.get("ip")),
                "country": record.get("country_short") or "",
                "country_long": record.get("country_long") or "",
            }

    def _after_connected(self, server: feed.Server, verification) -> None:
        country = server.country_short or "??"
        place = server.country_long or country
        previous = self._last_server or {}
        previous_ip = str(previous.get("ip") or "")
        switched = bool(previous_ip) and previous_ip != server.ip
        if switched:
            same_country = (previous.get("country") or "").upper() == country.upper()
            was = previous.get("country_long") or previous.get("country") or "another relay"
            where = (
                f"in {place}"
                if same_country
                else f"from {was} to {place}"
            )
            self._emit(
                "switched",
                f"Switched {where} - {server.ip}",
                {
                    "server": {"ip": server.ip, "country": country,
                               "endpoint": server.endpoint},
                    "previous": previous,
                    "same_country": same_country,
                },
            )
        else:
            self._emit(
                "connected",
                f"Connected to {place} - {server.ip}",
                {"server": {"ip": server.ip, "country": country, "endpoint": server.endpoint}},
            )
        self._last_server = {
            "ip": server.ip,
            "country": country,
            "country_long": server.country_long or country,
        }
        self._set_op("", "")
        if self.settings.block_ipv6:
            ok, detail = guard.contain(self.log)
            if not ok:
                self._emit("warning", detail)
        self._refresh_status(force=True)

    # -- fastest relay ----------------------------------------------------
    def _fastest_result(self, action: str, detail: str) -> None:
        """Inline status for the Overview button; never a Windows toast."""
        with self._lock:
            self._fastest = {
                "id": int(self._fastest.get("id") or 0) + 1,
                "at": time.time(),
                "action": action,
                "detail": detail,
            }

    def _find_better_relay(self, current_ip: str | None, *, force: bool = False):
        """Probe the current country and return a relay worth switching to.

        ``None`` means the current relay is still the fastest (or no relay
        answered). A new relay must be at least 15% faster to avoid switching
        back and forth on measurement noise.
        """
        country = (getattr(self.settings, "home_country", "") or "").upper()
        self._set_op("checking", "Measuring the fastest relays ...")
        try:
            self._discovery_now(refresh=force)
            candidates = self._filtered([country] if country else [])
            if not candidates and country:
                candidates = self._filtered([])
            if not candidates:
                return None
            pool = select.sort_by(candidates, "score")[:CONNECT_POOL]
            current_server = next(
                (server for server in candidates if server.ip == current_ip), None
            ) if current_ip else None
            if current_server is not None and all(
                server.ip != current_server.ip for server in pool
            ):
                pool.append(current_server)
            self._set_op("checking", f"Measuring {len(pool)} relays ...")
            ranked = select.rank(probe.probe_settings(pool, self.settings))
            with self._lock:
                for probed in ranked:
                    if probed.latency_ms is not None:
                        self._latency[probed.ip] = probed.latency_ms
            reachable = [server for server in ranked if server.latency_ms is not None]
            if not reachable:
                return None
            best = reachable[0]
            if not current_ip:
                return best
            if best.ip == current_ip:
                return None
            current = next(
                (server for server in reachable if server.ip == current_ip), None
            )
            if current is not None and current.latency_ms and best.latency_ms:
                if best.latency_ms >= current.latency_ms * 0.85:
                    return None
            return best
        finally:
            self._set_op("")

    def _better_relay(self, current: feed.Server):
        """Supervisor callback: only when the user opted into auto switching."""
        if not getattr(self.settings, "auto_switch_fastest", False):
            return None
        try:
            return self._find_better_relay(current.ip, force=True)
        except Exception as exc:
            self.log.warn(f"ui: fastest check failed: {exc}")
            return None

    def connect_fastest(self, *, auto: bool = False) -> tuple[bool, str]:
        # `auto` only distinguishes the periodic supervisor probe from the
        # user-pressed button; both must use a fresh feed.
        """Refresh the feed, measure, and switch only if something is faster.

        With a live supervisor the switch happens inside the watch loop: the
        tunnel is retargeted, and ``_after_connected`` raises the usual switch
        notification. If the current relay is still the best, nothing happens:
        no reconnect, no notification.
        """
        if self._fastest_running:
            return False, "A fastest check is already running."
        self._fastest_running = True
        try:
            record = state.load_session(self.store) or {}
            current_ip = str(record.get("ip") or "") or None
            if self._supervisor is not None:
                best = self._find_better_relay(current_ip, force=not auto)
                if best is None:
                    self._fastest_result(
                        "keep", "This relay is still the fastest; no reconnect."
                    )
                    return True, "This relay is still the fastest."
                self._supervisor.request_switch(best)
                place = best.country_long or best.country_short or "another relay"
                self._fastest_result(
                    "switch", f"A faster relay was found in {place}; switching ..."
                )
                return True, f"Switching to {place} - {best.ip}."

            if self.busy():
                return False, "An action is already running."
            best = self._find_better_relay(current_ip, force=True)
            if best is None:
                detail = (
                    "This relay is still the fastest; no reconnect."
                    if current_ip else "No relay answered on its SoftEther port."
                )
                self._fastest_result("keep" if current_ip else "error", detail)
                return current_ip is not None, detail
            if current_ip and best.ip == current_ip:
                self._fastest_result(
                    "keep", "This relay is still the fastest; no reconnect."
                )
                return True, "This relay is still the fastest."
            if current_ip:
                self._set_op("disconnecting", "Switching to a faster relay ...")
                self._disconnect_worker(notify=False, keep_last=True)
            country = (getattr(self.settings, "home_country", "") or "").upper()
            self._fastest_result(
                "switch",
                f"Connecting to the fastest relay in {best.country_short or country or 'any country'} ...",
            )
            ok, detail = self.connect(
                country=country,
                fastest=not country,
                watch=bool(getattr(self.settings, "stay_connected", True)),
            )
            if not ok:
                self._fastest_result("error", f"Could not connect: {detail}")
            return ok, detail
        except (feed.FeedError, TunnelError, VpncmdError, OSError, ValueError) as exc:
            self.log.error(f"ui: fastest check failed: {exc}")
            self._fastest_result("error", f"Fastest check failed: {exc}")
            return False, str(exc)
        finally:
            self._fastest_running = False

    def disconnect(self, *, wait: bool = True) -> tuple[bool, str]:
        """Always proceed, even while a connect is still finishing.

        An explicit disconnect must never be refused because a background
        worker is alive: the worker is told to stop, awaited, and then the
        teardown runs. This was a real bug - pressing Disconnect right after
        "Connected" did nothing.
        """
        self._set_op("disconnecting", "Closing the tunnel ...")

        def worker() -> None:
            current = self._thread
            if (
                current is not None
                and current is not threading.current_thread()
                and current.is_alive()
            ):
                supervisor = self._supervisor
                if supervisor is not None:
                    supervisor.request_stop()
                current.join(timeout=30)
            self._disconnect_worker()

        with self._lock:
            self._thread = threading.Thread(
                target=worker, name="vpngate-disconnect", daemon=True
            )
            self._thread.start()
        if wait:
            self._thread.join(timeout=60)
        return True, ""

    def _disconnect_worker(self, *, notify: bool = True, keep_last: bool = False) -> None:
        record = state.load_session(self.store) or {}
        try:
            supervisor = self._supervisor
            if supervisor is not None:
                supervisor.request_stop()
        except Exception:
            pass
        try:
            report = SoftEtherDriver(self.settings, log=self.log).stop()
        except (TunnelError, VpncmdError, OSError) as exc:
            report = f"stop: {exc}"
            self.log.warn(f"ui: {report}")
        ok, detail = guard.release(self.log)
        if not ok:
            self.log.warn(f"ui: {detail}")
        blocked = list(record.get("ipv6_blocked") or [])
        if blocked:
            try:
                leaks.unblock_ipv6(blocked)
            except leaks.LeakError as exc:
                self.log.warn(f"ui: ipv6 restore: {exc}")
        state.clear_session(self.store)
        if not keep_last:
            self._last_server = None
        self._fallback_country = ""
        self._set_op("")
        if notify:
            self._emit("disconnected", "Disconnected. You are on your normal connection.")
        self._refresh_status(force=True)

    # -- about / updates --------------------------------------------------
    def _update_worker(self) -> None:
        if self._update_checking:
            return
        self._update_checking = True
        try:
            result = updates.check()
        except Exception as exc:  # never let a version check break startup
            result = {
                "ok": False, "current": __version__, "latest": None,
                "available": False, "url": updates.RELEASES_URL,
                "notes": "", "checked_at": time.time(), "error": str(exc),
            }
        finally:
            self._update_checking = False
        with self._lock:
            self._update = result
        if result.get("available"):
            self._emit(
                "update",
                f"VPnGate {result['latest']} is available (you have {result['current']}).",
                {"update": result},
            )

    def check_for_updates(self) -> dict:
        """Blocking check, used by the About page's button."""
        self._update_checking = True
        try:
            result = updates.check()
        finally:
            self._update_checking = False
        with self._lock:
            self._update = result
        return result

    def open_url(self, url: str) -> str:
        """Open one of the project's own pages in the default browser."""
        import webbrowser

        allowed = (
            f"https://github.com/{updates.REPO}",
            "https://www.vpngate.net/",
            "https://www.softether.org/",
        )
        target = (url or "").strip()
        if not any(target.startswith(prefix) for prefix in allowed):
            return ""
        try:
            webbrowser.open(target)
            return target
        except Exception:
            return ""

    def open_update(self) -> str:
        result = self._update or {}
        return self.open_url(str(result.get("url") or updates.RELEASES_URL))

    # -- diagnostics ------------------------------------------------------
    def run_doctor(self) -> dict:
        checks = doctor(self.settings)
        return {
            "ok": not any(check.fatal and not check.ok for check in checks),
            "checks": [
                {"name": check.name, "ok": check.ok, "fatal": check.fatal,
                 "detail": check.detail}
                for check in checks
            ],
        }

    def run_leak(self) -> dict:
        report = leaks.check(self.settings, log=self.log)
        payload = report.to_dict()
        payload["ipv6_contained"] = self._contained()
        return payload

    def set_ipv6(self, block: bool) -> dict:
        ok, detail = guard.contain(self.log) if block else guard.release(self.log)
        self._ipv6_contained = ok if block else not ok
        self._ipv6_at = time.time()
        self._refresh_status(force=True)
        return {"ok": ok, "detail": detail}

    def log_tail(self, lines: int = 160) -> list[str]:
        path = Path(self.log.path)
        try:
            with path.open("rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                window = min(size, 96 * 1024)
                handle.seek(size - window)
                text = handle.read().decode("utf-8", errors="replace")
        except OSError:
            return []
        return text.splitlines()[-max(1, int(lines)):]

    def open_path(self, which: str = "log") -> str:
        import os

        target = Path(self.log.path).parent if which == "log" else config.state_dir()
        try:
            os.startfile(str(target))  # type: ignore[attr-defined]
            return str(target)
        except OSError:
            return ""

    # -- settings ---------------------------------------------------------
    def save_settings(self, patch: dict) -> tuple[bool, str]:
        current = config.load()
        known = {field.name: field for field in fields(config.Settings)}
        defaults = config.Settings()
        for key, value in (patch or {}).items():
            if key not in known:
                continue
            base = getattr(current, key)
            if base is None:
                base = getattr(defaults, key)
            try:
                if isinstance(base, bool):
                    coerced = _to_bool(value)
                elif isinstance(base, int):
                    coerced = int(float(value))
                elif isinstance(base, float):
                    coerced = float(value)
                elif isinstance(base, list):
                    coerced = _to_list(value)
                elif base is None:
                    coerced = None if value in (None, "") else str(value)
                else:
                    coerced = str(value)
            except (TypeError, ValueError) as exc:
                return False, f"{key.replace('_', ' ')}: {exc}"
            if key in {"probe_workers", "connect_attempts", "watchdog_failures",
                       "verify_attempts", "probe_attempts", "refetch_rounds"}:
                coerced = max(1, coerced)
            if key in {"watchdog_interval", "blacklist_ttl", "feed_ttl", "max_sessions",
                       "auto_refresh_interval"}:
                coerced = max(1, coerced)
            if key == "fastest_check_interval":
                coerced = max(60, coerced)
            if key == "home_country":
                coerced = str(coerced or "").strip().upper()
            if key in {"primary_color", "secondary_color"}:
                coerced = config.normalise_colour(
                    coerced, getattr(defaults, key)
                )
            if key == "close_action":
                coerced = str(coerced or "").strip().lower()
                if coerced not in {"tray", "quit"}:
                    coerced = "tray"
            setattr(current, key, coerced)
        try:
            current.save()
        except OSError as exc:
            return False, f"Could not save settings: {exc}"
        check_updates_now = bool(current.check_updates) and not bool(getattr(self.settings, "check_updates", True))
        # Update the shared Settings object in place: the running supervisor,
        # driver and tray hold this instance, and a rebind would leave them on
        # the old values until the next connect.
        with self._lock:
            for key, value in vars(current).items():
                setattr(self.settings, key, value)
        if self._supervisor is not None:
            self._supervisor.switch_interval = max(
                60, int(self.settings.fastest_check_interval or 300)
            )
        self._discovery = None
        if check_updates_now and self._running:
            threading.Thread(
                target=self._update_worker, name="vpngate-update", daemon=True
            ).start()
        return True, "Settings saved"

    def set_autostart(self, enabled: bool) -> tuple[bool, str]:
        ok, detail = autostart.set_enabled(bool(enabled))
        if ok:
            self._notice_set("ok", detail)
        return ok, detail
