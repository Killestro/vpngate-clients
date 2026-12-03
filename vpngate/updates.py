"""Check GitHub for a newer VPnGate release.

Standard library only and read-only: one HTTPS GET to the public GitHub API for
this repository's latest release. The UI never talks to GitHub itself (the page
CSP allows only the local control server), so the About page asks the Hub and
this module does the request.

No auto-download, no auto-install, no telemetry: a version comparison and a link.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from . import __version__

REPO = "Killestro/vpngate-windows"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{REPO}/releases"
TIMEOUT = 8.0
USER_AGENT = f"VPnGate/{__version__} (Windows)"


def _parse(text: str) -> tuple[int, ...]:
    """``v1.2.3`` / ``1.2.3-beta`` -> ``(1, 2, 3)``; junk pieces are dropped."""
    cleaned = (text or "").strip().lstrip("vV")
    parts: list[int] = []
    for piece in cleaned.replace("-", ".").replace("+", ".").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def is_newer(latest: str, current: str = __version__) -> bool:
    """True when ``latest`` is a higher release than ``current``."""
    left, right = _parse(latest), _parse(current)
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)) > right + (0,) * (width - len(right))


def check(current: str = __version__, timeout: float = TIMEOUT) -> dict:
    """Latest published release, compared with the running version."""
    result = {
        "ok": False,
        "current": current,
        "latest": None,
        "available": False,
        "url": RELEASES_URL,
        "notes": "",
        "published_at": None,
        "checked_at": time.time(),
        "error": "",
    }
    request = urllib.request.Request(
        API_URL,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            result["ok"] = True
            result["error"] = "No published release yet."
        else:
            result["error"] = f"GitHub answered HTTP {exc.code}."
        return result
    except (urllib.error.URLError, OSError, ValueError) as exc:
        result["error"] = f"Could not reach GitHub: {exc}"
        return result

    if not isinstance(payload, dict):
        result["error"] = "Unexpected answer from GitHub."
        return result
    tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    if not tag:
        result["error"] = "GitHub returned no release tag."
        return result

    result["ok"] = True
    result["latest"] = tag.lstrip("vV")
    result["available"] = is_newer(result["latest"], current)
    result["url"] = str(payload.get("html_url") or RELEASES_URL)
    result["published_at"] = payload.get("published_at")
    body = str(payload.get("body") or "").strip()
    result["notes"] = body[:4000]
    return result
