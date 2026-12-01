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
from . import session, state, traffic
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
        self._probe_at = 0.0
        self._running = False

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
        }

    # -- feed / servers ---------------------------------------------------
    def _discovery_now(self, refresh: bool = False) -> feed.Discovery:
        now = time.time()
        if refresh or self._discovery is None or now - self._discovery_at > 60.0:
            self._discovery = feed.discover(
                self.settings, force=refresh, store=self.store, log=self.log
            )
            self._discovery_at = now
        return self._discovery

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
            "total": len(servers),
            "servers": rows,
            "countries": [
                {"cc": cc, "name": name, "count": count}
                for cc, name, count in select.country_summary(discovery.servers)
            ],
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
            candidates = self._filtered([request.get("country")] if request.get("country") else [])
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
        country = request.get("country") or ""
        fastest = bool(request.get("fastest"))

        def candidates(refresh: bool) -> list[feed.Server]:
            servers = self._filtered([] if fastest else ([country] if country else []), refresh)
            scope = "any country" if fastest or not country else country.upper()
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
            self.settings, self.store, self.log, candidates=candidates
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

    def _after_connected(self, server: feed.Server, verification) -> None:
        country = server.country_short or "??"
        self._emit(
            "connected",
            f"Connected to {server.country_long or country} - {server.ip}",
            {"server": {"ip": server.ip, "country": country, "endpoint": server.endpoint}},
        )
        self._set_op("", "")
        if self.settings.block_ipv6:
            ok, detail = guard.contain(self.log)
            if not ok:
                self._emit("warning", detail)
        self._refresh_status(force=True)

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

    def _disconnect_worker(self) -> None:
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
        self._set_op("")
        self._emit("disconnected", "Disconnected. You are on your normal connection.")
        self._refresh_status(force=True)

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
            if key in {"watchdog_interval", "blacklist_ttl", "feed_ttl", "max_sessions"}:
                coerced = max(1, coerced)
            setattr(current, key, coerced)
        try:
            current.save()
        except OSError as exc:
            return False, f"Could not save settings: {exc}"
        with self._lock:
            self.settings = current
        self._discovery = None
        return True, "Settings saved"

    def set_autostart(self, enabled: bool) -> tuple[bool, str]:
        ok, detail = autostart.set_enabled(bool(enabled))
        if ok:
            self._notice_set("ok", detail)
        return ok, detail
