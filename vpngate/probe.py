"""TCP probe of the SoftEther listener, concurrent, min-of-N."""

from __future__ import annotations

import socket
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from . import config
from .feed import Server


def tcp_latency(
    ip: str,
    port: int,
    *,
    timeout: float = 1.5,
    attempts: int = 3,
) -> float | None:
    """Best of `attempts` TCP handshakes, in milliseconds. None = unreachable."""
    best: float | None = None
    for _ in range(max(1, attempts)):
        started = time.perf_counter()
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                elapsed = (time.perf_counter() - started) * 1000.0
        except OSError:
            continue
        best = elapsed if best is None else min(best, elapsed)
    return best


def probe_servers(
    servers: list[Server],
    *,
    timeout: float = 1.5,
    attempts: int = 3,
    workers: int = 24,
    on_result: Callable[[Server], None] | None = None,
) -> list[Server]:
    """Probe in place; return the reachable ones (latency_ms set)."""
    if not servers:
        return []
    workers = max(1, min(workers, len(servers)))
    reachable: list[Server] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                tcp_latency,
                server.ip,
                server.se_port or 443,
                timeout=timeout,
                attempts=attempts,
            ): server
            for server in servers
        }
        for future in as_completed(futures):
            server = futures[future]
            try:
                server.latency_ms = future.result()
            except Exception:  # a probe must never take the sweep down
                server.latency_ms = None
            if server.latency_ms is not None:
                reachable.append(server)
            if on_result is not None:
                on_result(server)
    return reachable


def probe_settings(
    servers: list[Server],
    settings: config.Settings,
    on_result: Callable[[Server], None] | None = None,
) -> list[Server]:
    return probe_servers(
        servers,
        timeout=settings.probe_timeout,
        attempts=settings.probe_attempts,
        workers=settings.probe_workers,
        on_result=on_result,
    )
