"""M7: the foreground supervisor - connect, verify, watch, fail over.

One `SoftEtherDriver` for the whole run and the state machine from plan
§4.8-§4.9:

* watch the tunnel every `watchdog_interval` seconds using facts read from the
  OS (`Verification`), never vpncmd text;
* `watchdog_failures` consecutive bad checks -> blacklist the node, tear it
  down, try the next candidate;
* when the candidate sweep runs dry, refetch both feeds (`refetch_rounds`) and
  sweep again, then give up with a reason instead of spinning forever.

`session.json` is updated on every check, so `status` stays honest even if the
watcher is killed.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from . import config, feed, state, ui
from .feed import Server
from .softether import SoftEtherDriver, TunnelError, Verification
from .state import Blacklist, Log, Store
from .vpncmd import VpncmdError


@dataclass
class Outcome:
    server: Server | None = None
    verification: Verification | None = None
    attempts: int = 0
    failovers: int = 0
    reason: str = ""


class Supervisor:
    def __init__(
        self,
        settings: config.Settings,
        store: Store,
        log: Log,
        *,
        candidates: Callable[[bool], list[Server]],
        driver: SoftEtherDriver | None = None,
        on_connected: Callable[[Server, Verification], None] | None = None,
        better: Callable[[Server], Server | None] | None = None,
        switch_interval: int = 300,
    ) -> None:
        self.settings = settings
        self.store = store
        self.log = log
        self.candidates = candidates
        self.driver = driver or SoftEtherDriver(settings, log=log)
        self.blacklist = Blacklist(store, settings.blacklist_ttl)
        self.on_connected = on_connected
        # Optional "is something faster available?" probe (auto switch), and a
        # one-shot request from the Overview button.
        self.better = better
        self.switch_interval = max(60, int(switch_interval))
        self.pending_switch: Server | None = None
        self.attempts = 0
        self.failovers = 0
        # A UI can stop a watch loop without killing the process; Ctrl+C in the
        # CLI takes the same "interrupted" path.
        self.stop_requested = threading.Event()

    def request_stop(self) -> None:
        self.stop_requested.set()

    def request_switch(self, server: Server) -> None:
        """Ask the watch loop to move to this relay (checked every second)."""
        self.pending_switch = server

    # -- entry point -----------------------------------------------------
    def run(self) -> Outcome:
        settings = self.settings
        pending: deque[Server] = deque()
        rounds = 0

        while True:
            if self.stop_requested.is_set():
                self.log.info("watchdog: stop requested; tunnel left up")
                return Outcome(
                    attempts=self.attempts, failovers=self.failovers, reason="interrupted"
                )
            if not pending:
                if rounds > settings.refetch_rounds:
                    reason = f"no usable node after {rounds} sweep(s)"
                    self.log.error(f"watchdog: {reason}")
                    return Outcome(
                        attempts=self.attempts, failovers=self.failovers, reason=reason
                    )
                refresh = rounds > 0
                rounds += 1
                try:
                    fresh = self.candidates(refresh)
                except (feed.FeedError, OSError, ValueError) as exc:
                    # A dead feed must not take the watcher down silently; log it,
                    # back off, and let the round cap end the run with a reason.
                    self.log.warn(f"watchdog: candidate fetch failed: {exc}")
                    print(ui.note(f"{ui.paint('feed unavailable:', 'yellow')} {exc}"))
                    fresh = []
                    time.sleep(10)
                pending = deque(fresh)
                if refresh and pending:
                    print(ui.step(f"refetched the feed: {len(pending)} candidate(s)"))
                if pending:
                    self.log.info(f"watchdog: sweep {rounds}, {len(pending)} candidate(s)")
                else:
                    self.log.warn("watchdog: sweep produced no candidate")
                continue

            server = pending.popleft()
            if server.ip in self.blacklist:
                continue

            self.attempts += 1
            hint = (
                f"{server.latency_ms:.0f} ms"
                if server.latency_ms is not None
                else f"{server.sessions} sessions"
            )
            print(ui.step(
                f"attempting {ui.paint(server.label(), 'bold')}  "
                f"{ui.hint(hint)}  (#{self.attempts})"
            ))
            try:
                verification = self.driver.start(server)
            except (TunnelError, VpncmdError) as exc:
                self.blacklist.add(server.ip, "connect failed")
                self.log.warn(f"watchdog: connect {server.ip} failed: {exc}")
                print(ui.note(f"{ui.paint('failed:', 'bright_red')} {exc}"))
                continue

            self._record(server, verification)
            print(
                f"{ui.badge('connected')} {ui.paint(server.label(), 'bold')}  "
                f"{ui.hint(verification.summary())}"
            )
            self.log.info(f"watchdog: watching {server.label()}")
            if self.on_connected is not None:
                self.on_connected(server, verification)

            result = self._watch(server, verification)
            if isinstance(result, tuple):
                _reason, target = result
                self.log.info(
                    f"watchdog: switching to a faster relay {target.label()}"
                )
                print(ui.step(
                    f"switching to a faster relay: {ui.paint(target.label(), 'bold')}"
                ))
                pending.appendleft(target)
                continue
            if result == "interrupted":
                return Outcome(
                    server, verification, self.attempts, self.failovers, "interrupted"
                )

            self.failovers += 1
            self.blacklist.add(server.ip, "watchdog lost the tunnel")
            self.log.warn(
                f"watchdog: dropped {server.ip}; failover #{self.failovers}"
            )
            print(ui.warn(
                f"lost {server.ip}: blacklisted for "
                f"{self.settings.blacklist_ttl // 60} min, switching node"
            ))

    # -- watch loop ------------------------------------------------------
    def _watch(self, server: Server, verification: Verification) -> str | tuple[str, Server]:
        settings = self.settings
        failures = 0
        needed = max(1, settings.watchdog_failures)
        beat = time.time() + 60
        started = time.time()
        interval = max(1, settings.watchdog_interval)
        next_better = time.time() + self.switch_interval
        line = ui.StatusLine()  # live footer: badge + endpoint + egress + countdown

        while True:
            idle = self._idle(
                line, interval, server, verification, failures, needed, started
            )
            if idle == "switch":
                target = self.pending_switch
                self.pending_switch = None
                line.close()
                print()
                if target is None:
                    continue
                self.log.info(f"watchdog: switching to {target.label()}")
                try:
                    self.driver.stop()
                except (TunnelError, VpncmdError) as exc:
                    self.log.warn(f"watchdog: stop before switch: {exc}")
                return ("switch", target)
            if not idle:
                line.close()
                print()
                print(ui.warn(
                    "watch interrupted: the tunnel stays connected "
                    "(run `vpngate disconnect` to stop it)"
                ))
                self.log.info("watchdog: interrupted by the user; tunnel left up")
                return "interrupted"

            if self.better is not None and time.time() >= next_better:
                next_better = time.time() + self.switch_interval
                try:
                    candidate = self.better(server)
                except Exception as exc:
                    candidate = None
                    self.log.warn(f"watchdog: fastest check failed: {exc}")
                if candidate is not None and candidate.ip != server.ip:
                    line.close()
                    print()
                    self.log.info(
                        f"watchdog: faster relay {candidate.label()}; switching"
                    )
                    try:
                        self.driver.stop()
                    except (TunnelError, VpncmdError) as exc:
                        self.log.warn(f"watchdog: stop before switch: {exc}")
                    return ("switch", candidate)

            try:
                snapshot = self.driver.inspect(server, verification.baseline_ip)
            except (VpncmdError, OSError) as exc:
                snapshot = None
                self.log.warn(f"watchdog: inspect failed: {exc}")

            healthy = snapshot is not None and snapshot.ok
            if healthy:
                if failures:
                    self.log.info(f"watchdog: recovered after {failures} failed check(s)")
                    line.log(ui.ok(f"watchdog: recovered after {failures} failed check(s)"))
                failures = 0
                if time.time() >= beat:
                    line.log(
                        f"   {ui.paint('watch', 'cyan')} {server.label()}: "
                        f"{ui.hint(snapshot.summary())}"
                    )
                    beat = time.time() + 60
                self._touch(failures)
                line.update(self._status_line(
                    server, snapshot, healthy, failures, needed, started
                ))
                continue

            failures += 1
            detail = snapshot.summary() if snapshot is not None else "no snapshot"
            self.log.warn(f"watchdog: check {failures}/{needed} failed: {detail}")
            line.log(ui.warn(f"watchdog: check {failures}/{needed} failed"))
            line.log(ui.note(ui.hint(detail)))
            self._touch(failures)
            line.update(self._status_line(
                server, snapshot, False, failures, needed, started
            ))
            if failures >= needed:
                line.close()
                try:
                    self.driver.stop()
                except (TunnelError, VpncmdError) as exc:
                    self.log.warn(f"watchdog: stop after failure: {exc}")
                return "lost"

    # -- live status footer ---------------------------------------------
    def _idle(
        self,
        line: ui.StatusLine,
        interval: int,
        server: Server,
        verification: Verification,
        failures: int,
        needed: int,
        started: float,
    ) -> bool | str:
        """Sleep between checks in 1s ticks, redrawing the footer each tick."""
        deadline = time.time() + interval
        while True:
            if self.stop_requested.is_set():
                return False
            if self.pending_switch is not None:
                return "switch"
            remaining = deadline - time.time()
            if remaining <= 0:
                return True
            line.update(self._status_line(
                server, verification, failures == 0, failures, needed, started, remaining
            ))
            try:
                time.sleep(min(1.0, max(0.05, remaining)))
            except KeyboardInterrupt:
                return False

    def _status_line(
        self,
        server: Server,
        snapshot: Verification | None,
        healthy: bool,
        failures: int,
        needed: int,
        started: float,
        remaining: float | None = None,
    ) -> str:
        if healthy:
            state = "watching"
        elif failures:
            state = "degraded"
        else:
            state = "connecting"
        egress = getattr(snapshot, "egress_ip", None) or "unknown"
        route = getattr(snapshot, "default_route", None) or "?"
        parts = [
            ui.badge(state),
            ui.paint(f"{server.country_short or '??'} {server.label()}", "bold"),
            f"up {ui.duration(time.time() - started)}",
            f"egress {egress}",
            f"route {route}",
            f"strikes {failures}/{needed}",
        ]
        if remaining is not None:
            parts.append(f"next check {int(remaining) + 1}s")
        return "  |  ".join(parts)

    # -- session.json ----------------------------------------------------
    def _record(self, server: Server, verification: Verification) -> None:
        state.save_session(self.store, {
            "ip": server.ip,
            "port": server.se_port,
            "country_short": server.country_short,
            "country_long": server.country_long,
            "account": self.settings.account_name,
            "started_at": time.time(),
            "adapter_ip": verification.adapter_ip,
            "egress_ip": verification.egress_ip,
            "baseline_ip": verification.baseline_ip,
            "watching": True,
            "failovers": self.failovers,
            "checks_failed": 0,
            "last_check": time.time(),
        })

    def _touch(self, failures: int) -> None:
        session = state.load_session(self.store)
        if not session:
            return
        session["last_check"] = time.time()
        session["checks_failed"] = failures
        session["failovers"] = self.failovers
        session["watching"] = True
        state.save_session(self.store, session)
