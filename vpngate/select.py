"""Filters and ranking. Pure functions over plain data: no I/O, no processes.

The same code runs on a PC and (later) on a phone, which is why nothing here
knows about vpncmd, sockets or the filesystem.
"""

from __future__ import annotations

from .feed import Server


def normalize_country(value: str) -> str:
    return (value or "").strip().upper()


def matches_country(server: Server, wanted: str) -> bool:
    wanted = normalize_country(wanted)
    return wanted in (
        normalize_country(server.country_short),
        normalize_country(server.country_long),
    )


def filter_servers(
    servers: list[Server],
    *,
    countries: list[str] | tuple[str, ...] = (),
    exclude: list[str] | tuple[str, ...] = (),
    min_speed_mbps: float = 0.0,
    max_sessions: int | None = None,
    blacklist=None,
    require_port: bool = True,
) -> list[Server]:
    """Step 1 of the plan: cheap, explainable filters."""
    countries = [c for c in countries if c]
    exclude = [c for c in exclude if c]
    min_speed_bps = max(0.0, min_speed_mbps) * 1_000_000
    kept: list[Server] = []
    for server in servers:
        if require_port and not server.port_known:
            continue
        if countries and not any(matches_country(server, c) for c in countries):
            continue
        if exclude and any(matches_country(server, c) for c in exclude):
            continue
        if server.speed_bps < min_speed_bps:
            continue
        if max_sessions is not None and server.sessions > max_sessions:
            continue
        if blacklist is not None and server.ip in blacklist:
            continue
        kept.append(server)
    return kept


def rank(candidates: list[Server]) -> list[Server]:
    """Measured latency first, then port 443, then fewer sessions, then score.

    Candidates whose probes all failed sort last; within that group the feed's
    own ping (a historical average from VPNGate's vantage point) is the only
    hint available.
    """
    return sorted(
        candidates,
        key=lambda s: (
            s.latency_ms is None,
            s.latency_ms if s.latency_ms is not None else (s.ping if s.ping is not None else 9999),
            -(1 if s.se_port == 443 else 0),
            s.sessions,
            -s.score,
        ),
    )


def sort_by(servers: list[Server], key: str) -> list[Server]:
    """`list` sorting: latency here means the feed's ping, not a probe."""
    key = (key or "score").lower()
    if key == "sessions":
        return sorted(servers, key=lambda s: (s.sessions, -s.score))
    if key == "latency":
        return sorted(
            servers,
            key=lambda s: (s.ping is None, s.ping if s.ping is not None else 9999, -s.score),
        )
    if key == "speed":
        return sorted(servers, key=lambda s: (-s.speed_bps, -s.score))
    return sorted(servers, key=lambda s: (-s.score, s.ping is None, s.ping or 9999))


def country_summary(servers: list[Server]) -> list[tuple[str, str, int]]:
    """(short, long, count), biggest first."""
    counts: dict[str, list] = {}
    for server in servers:
        entry = counts.setdefault(server.country_short, [server.country_long, 0])
        entry[1] += 1
    return sorted(
        ((short, long_, count) for short, (long_, count) in counts.items()),
        key=lambda row: (-row[2], row[0]),
    )


def pick(candidates: list[Server], wanted: str) -> Server | None:
    """Manual selection: a 1-based number from a printed table, or an IP."""
    text = str(wanted).strip()
    if not text:
        return None
    if text.isdigit():
        index = int(text)
        if 1 <= index <= len(candidates):
            return candidates[index - 1]
        return None
    for server in candidates:
        if server.ip == text or server.hostname == text:
            return server
    return None
